"""Map the publishers a planner said not to run on to entries in our publisher catalog.

A request says "don't run on DNN or Hollow Peak"; the plan works with catalog entries.
Mapping is mostly deterministic, and only the leftovers go to the model:

  1. exact name or alias match          code     "DNN" -> Dispatch Now News Network
  2. a parent brings its properties     code     excluding a company excludes what it owns
  3. anything else                      model    "Hollow Peak" -> Hollow Peak Media

Two safety properties hold whatever the model says:
  - Mapping only WIDENS what is excluded. The names the planner gave stay excluded as
    given, so a wrong or failed mapping can never remove an exclusion.
  - Every id the model returns is checked against the catalog; unknown ids are rejected.
The planner confirms the result on the Verify screen.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from planner.model import ModelClient, OutputSpec
from planner.names import norm_name
from planner.schema import SchemaError

OUTPUT_NAME = "publisher_mapping"

SYSTEM_PROMPT = """\
You match publisher names a planner wrote in a request to entries in a publisher catalog.

Rules:
- Use only ids that appear in the catalog you are given. Never invent an id.
- Match a name to the entry it clearly refers to, even if it is shortened, misspelled or \
described loosely.
- If a name could refer to more than one entry and you cannot tell which, include every \
candidate: the planner will confirm. Do not guess between companies with similar names \
without including the alternatives.
- If nothing in the catalog fits, return no ids for that name. Never stretch a match.
- Keep each rationale to one sentence.
"""


@dataclass(frozen=True)
class Publisher:
    id: str
    name: str
    kind: str = ""
    aliases: tuple[str, ...] = ()
    parent_id: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Publisher":
        return cls(raw["id"], raw["name"], raw.get("kind", ""), tuple(raw.get("aliases", ())), raw.get("parent_id"))


@dataclass(frozen=True)
class Resolution:
    requested: str
    publishers: tuple[Publisher, ...]  # what the name itself matched
    expanded: tuple[Publisher, ...] = ()  # properties added because a match is a parent
    how: str = "none"  # "exact" | "model" | "none"
    rationale: str = ""

    def all(self) -> list[Publisher]:
        return [*self.publishers, *self.expanded]


@dataclass(frozen=True)
class Rejected:
    publisher_id: str
    requested: str
    reason: str  # "not in catalog"


@dataclass(frozen=True)
class PublisherMapping:
    resolutions: tuple[Resolution, ...] = ()
    rejected: tuple[Rejected, ...] = ()

    def entities(self) -> list[Publisher]:
        seen: dict[str, Publisher] = {}
        for r in self.resolutions:
            for p in r.all():
                seen.setdefault(p.id, p)
        return list(seen.values())

    def entity_ids(self) -> list[str]:
        return [p.id for p in self.entities()]

    def unmatched(self) -> list[str]:
        return [r.requested for r in self.resolutions if not r.publishers]


def match_exact(name: str, catalog: Iterable[Publisher]) -> list[Publisher]:
    """Publishers whose name or alias is this name (ignoring case and spacing)."""
    key = norm_name(name)
    return [p for p in catalog if key == norm_name(p.name) or key in {norm_name(a) for a in p.aliases}]


def children_of(parents: Iterable[Publisher], catalog: Iterable[Publisher]) -> list[Publisher]:
    parent_ids = {p.id for p in parents}
    return [c for c in catalog if c.parent_id in parent_ids]


def mapping_output() -> OutputSpec:
    return OutputSpec(
        OUTPUT_NAME,
        "For each requested publisher name, the catalog entries it refers to.",
        {
            "type": "object",
            "properties": {
                "mappings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "requested": {"type": "string", "description": "The name, copied as given."},
                            "publisher_ids": {"type": "array", "items": {"type": "string"}},
                            "rationale": {"type": "string"},
                        },
                        "required": ["requested", "publisher_ids", "rationale"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["mappings"],
            "additionalProperties": False,
        },
    )


def prompt_text(names: list[str], catalog: list[Publisher]) -> str:
    lines = ["## Publisher names to match"]
    lines += [f"{i}. {n}" for i, n in enumerate(names, 1)]
    lines += ["", "## Catalog (id | name | kind | parent id)"]
    lines += [f"{p.id} | {p.name} | {p.kind} | {p.parent_id or ''}" for p in catalog]
    return "\n".join(lines)


def parse_mapping(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items = raw.get("mappings") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise SchemaError("publisher mapping must have a 'mappings' list")
    for item in items:
        ok = (
            isinstance(item, dict)
            and isinstance(item.get("requested"), str)
            and isinstance(item.get("publisher_ids"), list)
            and all(isinstance(i, str) for i in item["publisher_ids"])
            and isinstance(item.get("rationale"), str)
        )
        if not ok:
            raise SchemaError(f"bad publisher mapping entry: {item!r}")
    return items


def exclusion_names(given: Iterable[str], entities: Iterable[Publisher]) -> list[str]:
    """What to exclude: the names exactly as the planner gave them, plus the catalog names
    they map to. The given names are always kept, so mapping can only widen."""
    names: dict[str, str] = {}
    for name in [*given, *(p.name for p in entities)]:
        names.setdefault(norm_name(name), name)
    return list(names.values())


def map_publishers(names: list[str], catalog: list[Publisher], client: ModelClient) -> PublisherMapping:
    by_id = {p.id: p for p in catalog}
    resolved: dict[str, tuple[list[Publisher], str, str]] = {}  # name -> (publishers, how, why)
    leftovers: list[str] = []
    for name in dict.fromkeys(names):  # each name once, in order
        hits = match_exact(name, catalog)
        if hits:
            resolved[name] = (hits, "exact", "Matches by name or alias.")
        else:
            leftovers.append(name)

    rejected: list[Rejected] = []
    if leftovers and catalog:
        raw = client.call_json(SYSTEM_PROMPT, prompt_text(leftovers, catalog), mapping_output())
        for item in parse_mapping(raw):
            ok: list[Publisher] = []
            for pid in item["publisher_ids"]:
                if pid in by_id:
                    ok.append(by_id[pid])
                else:
                    rejected.append(Rejected(pid, item["requested"], "not in catalog"))
            if item["requested"] in leftovers and ok:
                resolved[item["requested"]] = (ok, "model", item["rationale"])

    resolutions = []
    for name in dict.fromkeys(names):
        hits, how, why = resolved.get(name, ([], "none", ""))
        # a parent brings its properties
        extra = [c for c in children_of(hits, catalog) if c.id not in {h.id for h in hits}]
        resolutions.append(Resolution(name, tuple(hits), tuple(extra), how, why))
    return PublisherMapping(tuple(resolutions), tuple(rejected))
