"""Budget tiers are extracted in their own small model call.

The main extraction schema is already at the limit of what the API accepts for one
structured output (adding a tenth field made the API reject the whole request as a
"compiled grammar too large"). Tiers are rare and have their own shape, so they get a
dedicated call with its own small schema and prompt; extract_intent merges the result
into the extraction as the `budget_tiers` field, with the same source-and-quote evidence.
"""

from __future__ import annotations

from typing import Any

from planner.context import ContextBundle
from planner.model import ModelClient, OutputSpec
from planner.schema import SOURCES, Candidate, SchemaError

OUTPUT_NAME = "tier_extraction"

SYSTEM_PROMPT = """\
You look for alternative budgets a user wants planned side by side. Each source is \
labeled with a heading: "chat" is the user's typed message, "pdf" is an uploaded brief, \
and "advertiser_record" is the system record for the advertiser.

Rules:
- A budget tier (or scenario, or option) is one of several alternative total budgets, for \
example "show me options at $400K, $600K and $800K" or "price a good, better and best \
scenario". Report one entry per option with a short label and the total in US dollars.
- A single stated budget is NOT a tier. If a source states only one total budget, or none, \
return an empty list.
- Do not turn line items, per-publisher amounts or phases of one budget into tiers.
- Copy the supporting quote verbatim from the source. Never paraphrase it.
- Only report what a source actually states. Never guess or fill gaps.
"""


def tier_output() -> OutputSpec:
    return OutputSpec(
        OUTPUT_NAME,
        "The alternative budgets or scenarios the sources ask to be planned side by side.",
        {
            "type": "object",
            "properties": {
                "tiers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source": {"type": "string", "enum": list(SOURCES)},
                            "label": {"type": "string", "description": "Short name for the option."},
                            "budget_usd": {"type": "number", "description": "Total budget, US dollars."},
                            "quote": {"type": "string", "description": "Verbatim text from that source."},
                        },
                        "required": ["source", "label", "budget_usd", "quote"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["tiers"],
            "additionalProperties": False,
        },
    )


def parse_tiers(raw: dict[str, Any]) -> list[Candidate]:
    items = raw.get("tiers") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise SchemaError("tier extraction must have a 'tiers' list")
    candidates = []
    for item in items:
        ok = (
            isinstance(item, dict)
            and item.get("source") in SOURCES
            and isinstance(item.get("label"), str) and item["label"].strip()
            and isinstance(item.get("budget_usd"), (int, float)) and not isinstance(item["budget_usd"], bool)
            and item["budget_usd"] > 0
            and isinstance(item.get("quote"), str) and item["quote"].strip()
        )
        if not ok:
            raise SchemaError(f"bad budget tier: {item!r}")
        candidates.append(
            Candidate(
                source=item["source"],
                value={"label": item["label"].strip(), "budget_usd": item["budget_usd"]},
                quote=item["quote"],
            )
        )
    return candidates


def extract_tiers(bundle: ContextBundle, client: ModelClient) -> list[Candidate]:
    raw = client.call_json(system=SYSTEM_PROMPT, user=bundle.to_prompt_text(), spec=tier_output())
    return parse_tiers(raw)
