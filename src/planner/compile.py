"""Compile a prose rules document into structured rules, with a person in the loop.

Brand guidelines and agency rules arrive as prose. They are compiled once, at upload, into
the structured Rule format the harness enforces. The model only PROPOSES; nothing here is
applied until a person has reviewed every proposed rule.

  model        reads the document and proposes rules (type, hard or soft, values, quote)
  code         validates each proposal: the quote must appear verbatim in the document, the
               type and strength must be known, every value must appear in the document
  code         cross-checks hard vs soft against the wording and flags disagreements
  person       accepts, rejects or edits each rule; code refuses to save until every
               proposed rule has a decision

Statements the model sees that we cannot express (brand safety, viewability, permissions)
are listed as "unsupported" so a reviewer knows what was NOT captured, instead of them
vanishing silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from planner.agency import AgencyRuleSet
from planner.guidelines import RULE_TYPES, STRENGTHS, GuidelineSet, Rule
from planner.model import ModelClient, OutputSpec
from planner.schema import SchemaError

OUTPUT_NAME = "rule_compilation"
BRAND, AGENCY = "brand_guidelines", "agency_rules"
KINDS = {BRAND: "brand buying guidelines", AGENCY: "agency buying rules"}
ID_PREFIX = {BRAND: "gr", AGENCY: "ar"}

SYSTEM_PROMPT = """\
You turn a buying-rules document into structured rules. Two kinds of rule are supported:
- publisher_exclusion: publishers the buyer will not (hard) or would rather not (soft) run on. \
values = the publisher names.
- audience_provider_allow: the audience data providers that may be used. values = the provider \
names. Use hard when the document says only these may be used, soft when it only prefers them.

Hard or soft:
- hard = a requirement or prohibition with no discretion: "will not", "must", "never", "only", \
"do not".
- soft = a preference or something that can be waived: "avoid", "where possible", "prefer", \
"ideally", "try to", or anything that says exceptions may be approved.
When the wording is truly unclear, choose the safer reading (hard) and say why in the note.

Rules:
- Copy the quote verbatim from the document: the one sentence or clause that states the rule.
- Only use publisher and provider names that appear in the document. Never invent a name.
- One rule per statement. Do not merge a hard statement and a soft one into a single rule.
- section is the section number as written in the document (for example "1.1"), or an empty string.
- note is an empty string unless something about the rule needs a human's attention.
- List every statement about buying that you could NOT express as one of the two rule types \
(for example brand safety, content ratings, viewability, formats, or permissions) under \
unsupported, with a short reason. Do not list headings or background text.
"""

SOFT_MARKERS = ("avoid", "where possible", "prefer", "try to", "ideally", "if possible",
                "should", "recommend", "encourage", "exceptions may")
HARD_MARKERS = ("will not", "won't", "must", "never", "do not", "don't", "may not", "only",
                "prohibit", "not permitted", "forbid", "no ads", "does not buy", "not buy")


@dataclass(frozen=True)
class ProposedRule:
    rule: Rule
    note: str = ""
    flags: tuple[str, ...] = ()  # code's disagreements with the model, for the reviewer


@dataclass(frozen=True)
class Unsupported:
    quote: str
    reason: str


@dataclass(frozen=True)
class RejectedProposal:
    raw: dict[str, Any]
    reason: str


@dataclass(frozen=True)
class Compiled:
    kind: str
    document_text: str
    proposed: tuple[ProposedRule, ...] = ()
    unsupported: tuple[Unsupported, ...] = ()
    rejected: tuple[RejectedProposal, ...] = ()


def compile_output() -> OutputSpec:
    rule = {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": list(RULE_TYPES)},
            "strength": {"type": "string", "enum": list(STRENGTHS)},
            "values": {"type": "array", "items": {"type": "string"}},
            "quote": {"type": "string", "description": "Verbatim sentence or clause from the document."},
            "section": {"type": "string"},
            "note": {"type": "string"},
        },
        "required": ["type", "strength", "values", "quote", "section", "note"],
        "additionalProperties": False,
    }
    unsupported = {
        "type": "object",
        "properties": {"quote": {"type": "string"}, "reason": {"type": "string"}},
        "required": ["quote", "reason"],
        "additionalProperties": False,
    }
    return OutputSpec(
        OUTPUT_NAME,
        "The structured rules in the document, and the statements that could not be expressed.",
        {
            "type": "object",
            "properties": {
                "rules": {"type": "array", "items": rule},
                "unsupported": {"type": "array", "items": unsupported},
            },
            "required": ["rules", "unsupported"],
            "additionalProperties": False,
        },
    )


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def wording_flags(strength: str, quote: str) -> tuple[str, ...]:
    """Code's second opinion on hard vs soft, from the quote's own words."""
    q = _norm(quote)
    soft = [m for m in SOFT_MARKERS if m in q]
    hard = [m for m in HARD_MARKERS if m in q]
    if strength == "hard" and soft and not hard:
        return (f"Marked hard, but the wording reads as a preference ('{soft[0]}').",)
    if strength == "soft" and hard and not soft:
        return (f"Marked soft, but the wording reads as a requirement ('{hard[0]}').",)
    if soft and hard:
        return (f"Mixed wording ('{hard[0]}' and '{soft[0]}'): check hard vs soft.",)
    return ()


def _check_proposal(item: Any, doc: str) -> str | None:
    """Why a proposal is unusable, or None if it is fine."""
    if not isinstance(item, dict):
        return "not an object"
    if item.get("type") not in RULE_TYPES:
        return f"unknown rule type {item.get('type')!r}"
    if item.get("strength") not in STRENGTHS:
        return f"unknown strength {item.get('strength')!r}"
    values = item.get("values")
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
        return "values must be a non-empty list of names"
    quote = item.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return "no quote"
    if _norm(quote) not in doc:
        return "quote not found in the document"
    for v in values:
        if _norm(v) not in doc:
            return f"'{v}' does not appear in the document"
    return None


def parse_compilation(raw: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    rules, unsupported = (raw.get("rules"), raw.get("unsupported")) if isinstance(raw, dict) else (None, None)
    if not isinstance(rules, list) or not isinstance(unsupported, list):
        raise SchemaError("compilation must have 'rules' and 'unsupported' lists")
    return rules, unsupported


def compile_rules(text: str, kind: str, client: ModelClient) -> Compiled:
    """Ask the model for proposed rules, then validate every one against the document."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {sorted(KINDS)}")
    if not text.strip():
        raise ValueError("the document is empty")
    raw = client.call_json(
        SYSTEM_PROMPT + f"\nThe document is the {KINDS[kind]} of the buyer.",
        text,
        compile_output(),
    )
    raw_rules, raw_unsupported = parse_compilation(raw)
    doc = _norm(text)

    proposed: list[ProposedRule] = []
    rejected: list[RejectedProposal] = []
    seen: set[tuple] = set()
    for item in raw_rules:
        reason = _check_proposal(item, doc)
        if reason:
            rejected.append(RejectedProposal(item if isinstance(item, dict) else {"value": item}, reason))
            continue
        key = (item["type"], item["strength"], tuple(sorted(_norm(v) for v in item["values"])))
        if key in seen:
            continue  # the same rule twice is one rule
        seen.add(key)
        rule = Rule(
            id=f"{ID_PREFIX[kind]}_{len(proposed) + 1}",
            type=item["type"],
            strength=item["strength"],
            values=tuple(v.strip() for v in item["values"]),
            quote=item["quote"].strip(),
            section=(item.get("section") or "").strip(),
        )
        proposed.append(ProposedRule(rule, (item.get("note") or "").strip(),
                                     wording_flags(rule.strength, rule.quote)))

    unsupported = tuple(
        Unsupported(u["quote"].strip(), (u.get("reason") or "").strip())
        for u in raw_unsupported
        if isinstance(u, dict) and isinstance(u.get("quote"), str) and u["quote"].strip()
        and _norm(u["quote"]) in doc  # an invented statement is dropped, not shown
    )
    return Compiled(kind, text, tuple(proposed), unsupported, tuple(rejected))


# ---- the review -------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    accept: bool = True
    strength: str | None = None  # an edit; None keeps the proposal's
    values: tuple[str, ...] | None = None  # an edit; None keeps the proposal's


def apply_review(compiled: Compiled, decisions: dict[str, Decision]) -> list[Rule]:
    """The rules a person approved, with their edits. Refuses unless EVERY proposed rule has a
    decision: compiled rules are never applied unreviewed."""
    unreviewed = [p.rule.id for p in compiled.proposed if p.rule.id not in decisions]
    if unreviewed:
        raise ValueError(f"not reviewed yet: {', '.join(unreviewed)}")
    rules: list[Rule] = []
    for p in compiled.proposed:
        d = decisions[p.rule.id]
        if not d.accept:
            continue
        strength = d.strength or p.rule.strength
        values = tuple(v.strip() for v in (d.values if d.values is not None else p.rule.values))
        if strength not in STRENGTHS:
            raise ValueError(f"{p.rule.id}: strength must be one of {STRENGTHS}")
        if not values or not all(values):
            raise ValueError(f"{p.rule.id}: values must be a non-empty list of names")
        rules.append(Rule(p.rule.id, p.rule.type, strength, values, p.rule.quote, p.rule.section))
    return rules


def to_guideline_set(rules: list[Rule], advertiser_id: str, name: str, version: str, raw_text: str) -> GuidelineSet:
    return GuidelineSet(advertiser_id, name, version, raw_text, tuple(rules))


def to_agency_rule_set(rules: list[Rule], agency_id: str, name: str, version: str) -> AgencyRuleSet:
    return AgencyRuleSet(agency_id, name, version, tuple(rules))
