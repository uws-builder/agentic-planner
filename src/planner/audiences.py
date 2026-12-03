"""Map an audience description to segments in our catalog.

The model reads the audience descriptions and the catalog and proposes segment ids.
The harness enforces what must hold whatever the model says:
  - the model is only shown segments from allowed providers (boundary filter), and
  - every id it returns is checked against the catalog afterward; anything unknown or
    from a provider that isn't allowed is rejected, never passed on.

For now the whole catalog is loaded as context (it is small). A large catalog would
become a search tool behind the same checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from planner.model import ModelClient, OutputSpec
from planner.names import norm_name
from planner.schema import SchemaError

OUTPUT_NAME = "audience_mapping"
OUTPUT_DESCRIPTION = "For each audience description, the catalog segments that match it."

SYSTEM_PROMPT = """\
You map audience descriptions to segments from an audience catalog.

Rules:
- Use only segment ids that appear in the catalog you are given. Never invent an id.
- A description that combines several traits (an age range, an interest, a purchase \
behavior, an income level) needs one segment per trait. Pick the closest segment for each.
- Do not add segments the description does not ask for.
- If nothing in the catalog fits a description or part of it, leave that part out and \
say so in the rationale. Do not stretch a segment to cover it.
- Never drop a trait silently. Every trait in a description (including ones about where or how \
the audience is reached) gets a segment, or is listed in uncovered_traits. List each trait that no \
chosen segment covers, as a short phrase taken from the description. Use an empty list only when \
every trait is covered. A reviewer reads this list to find the gaps.
- Keep each rationale to one or two sentences.
"""


@dataclass(frozen=True)
class Segment:
    id: str
    provider: str
    path: str
    name: str
    description: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Segment":
        return cls(raw["id"], raw["provider"], raw["path"], raw["name"], raw.get("description", ""))


@dataclass(frozen=True)
class Selection:
    description: str
    segment: Segment
    rationale: str


@dataclass(frozen=True)
class Uncovered:
    """A trait in an audience description that no chosen segment covers, as the mapper says."""

    description: str
    trait: str


@dataclass(frozen=True)
class Rejected:
    segment_id: str
    description: str
    reason: str  # "not in catalog" | "provider not allowed"


@dataclass(frozen=True)
class AudienceMapping:
    selections: tuple[Selection, ...] = ()
    rejected: tuple[Rejected, ...] = ()
    unmatched: tuple[str, ...] = ()  # descriptions that ended with no valid segment
    uncovered: tuple[Uncovered, ...] = ()  # traits the mapper says no chosen segment covers

    def segment_ids(self) -> list[str]:
        seen: list[str] = []
        for s in self.selections:
            if s.segment.id not in seen:
                seen.append(s.segment.id)
        return seen


def visible_segments(segments: Iterable[Segment], allowed_providers: Iterable[str] | None) -> list[Segment]:
    """The boundary filter. None means no allow-list; an empty list means nothing is allowed."""
    if allowed_providers is None:
        return list(segments)
    allowed = {norm_name(p) for p in allowed_providers}
    return [s for s in segments if norm_name(s.provider) in allowed]


def mapping_output() -> OutputSpec:
    return OutputSpec(
        OUTPUT_NAME,
        OUTPUT_DESCRIPTION,
        {
            "type": "object",
            "properties": {
                "mappings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "description": {"type": "string", "description": "The audience description, copied as given."},
                            "segment_ids": {"type": "array", "items": {"type": "string"}},
                            "rationale": {"type": "string"},
                            "uncovered_traits": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Traits of this description that no chosen segment covers.",
                            },
                        },
                        "required": ["description", "segment_ids", "rationale", "uncovered_traits"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["mappings"],
            "additionalProperties": False,
        },
    )


def prompt_text(descriptions: list[str], visible: list[Segment]) -> str:
    lines = ["## Audience descriptions"]
    lines += [f"{i}. {d}" for i, d in enumerate(descriptions, 1)]
    lines += ["", "## Catalog (id | provider | path)"]
    lines += [f"{s.id} | {s.provider} | {s.path}" for s in visible]
    return "\n".join(lines)


def parse_mapping(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items = raw.get("mappings") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise SchemaError("audience mapping must have a 'mappings' list")
    for item in items:
        ok = (
            isinstance(item, dict)
            and isinstance(item.get("description"), str)
            and isinstance(item.get("segment_ids"), list)
            and all(isinstance(i, str) for i in item["segment_ids"])
            and isinstance(item.get("rationale"), str)
            and isinstance(item.get("uncovered_traits", []), list)
            and all(isinstance(t, str) for t in item.get("uncovered_traits", []))
        )
        if not ok:
            raise SchemaError(f"bad audience mapping entry: {item!r}")
    return items


def map_audience(
    descriptions: list[str],
    catalog: list[Segment],
    allowed_providers: Iterable[str] | None,
    client: ModelClient,
) -> AudienceMapping:
    visible = visible_segments(catalog, allowed_providers)
    if not descriptions or not visible:
        return AudienceMapping(unmatched=tuple(descriptions))  # nothing to ask the model

    raw = client.call_json(SYSTEM_PROMPT, prompt_text(descriptions, visible), mapping_output())
    by_id = {s.id: s for s in catalog}
    visible_ids = {s.id for s in visible}

    selections: list[Selection] = []
    rejected: list[Rejected] = []
    uncovered: list[Uncovered] = []
    matched: set[str] = set()
    for item in parse_mapping(raw):
        for trait in item.get("uncovered_traits", []):
            entry = Uncovered(item["description"], trait.strip())
            if entry.trait and entry not in uncovered:
                uncovered.append(entry)
        for seg_id in item["segment_ids"]:
            if seg_id not in by_id:
                rejected.append(Rejected(seg_id, item["description"], "not in catalog"))
            elif seg_id not in visible_ids:
                rejected.append(Rejected(seg_id, item["description"], "provider not allowed"))
            else:
                selections.append(Selection(item["description"], by_id[seg_id], item["rationale"]))
                matched.add(item["description"])
    unmatched = tuple(d for d in descriptions if d not in matched)
    return AudienceMapping(tuple(selections), tuple(rejected), unmatched, tuple(uncovered))
