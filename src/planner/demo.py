"""Canned model replies for the example cases.

What a perfect model would return for the two Summit Ridge cases. The UI's demo
mode replays these so illustrations are free and repeatable; the tests use the
same data to prove the pipeline wiring. They are not a measure of model quality.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CASES_DIR = Path(__file__).resolve().parents[2] / "cases"

DEMO_CASES = ("summit_ridge_clean", "summit_ridge_budget_conflict")

PUBLISHERS = ["Vortex Stream", "Hollow Peak Media", "Dispatch Now News Network"]
TIMEFRAME = {"start": "2027-03-01", "end": "2027-08-22"}


def has_canned(case_name: str) -> bool:
    return case_name in DEMO_CASES or (CASES_DIR / case_name / "canned.json").is_file()


def canned_mapping(case_name: str) -> dict[str, Any] | None:
    """What a perfect model returns for the audience-mapping step, if the case has one."""
    path = CASES_DIR / case_name / "canned_mapping.json"
    return json.loads(path.read_text()) if path.is_file() else None


def demo_response(case_name: str) -> dict[str, Any]:
    """What a perfect model returns for a case: built in for the two Summit Ridge cases,
    otherwise read from the case's own canned.json."""
    if case_name not in DEMO_CASES:
        path = CASES_DIR / case_name / "canned.json"
        if not path.is_file():
            raise KeyError(f"no canned response for case {case_name!r}")
        return json.loads(path.read_text())
    chat_budget = 800000 if "budget_conflict" in case_name else 1000000
    chat_quote = "$800,000" if chat_budget == 800000 else "$1,000,000"
    return {
        "advertiser": [
            {"source": "chat", "value": "Summit Ridge Outdoors", "quote": "Summit Ridge Outdoors"},
            {"source": "pdf", "value": "Summit Ridge Outdoors", "quote": "Summit Ridge Outdoors"},
            {"source": "advertiser_record", "value": "Summit Ridge Outdoors", "quote": "Summit Ridge Outdoors"},
        ],
        "budget_usd": [
            {"source": "chat", "value": chat_budget, "quote": chat_quote},
            {"source": "pdf", "value": 1000000, "quote": "$1,000,000"},
        ],
        "timeframe": [
            {"source": "pdf", "value": TIMEFRAME, "quote": "March 1 – August 22, 2027"},
        ],
        "goal_metric": [
            {
                "source": "pdf",
                "value": "reach and frequency",
                "quote": "Build reach and frequency against the target audience",
            },
            {
                "source": "pdf",
                "value": "qualified site traffic and purchases",
                "quote": "Drive qualified traffic and purchases to summitridgeoutdoors.example during each flight",
            },
        ],
        "target_audience": [
            {
                "source": "pdf",
                "value": ["Primary: U.S. adults 25-54 who hike, camp or spend regular time outdoors"],
                "quote": "The primary audience is U.S. adults 25–54 who hike, camp or spend regular time outdoors",
            },
            {
                "source": "pdf",
                "value": ["Secondary: adults 55-64"],
                "quote": "Adults 55–64",
            },
        ],
        "restricted_publishers": [
            {"source": "chat", "value": ["Vortex Stream"], "quote": "Don't run on Vortex Stream"},
            {
                "source": "pdf",
                "value": PUBLISHERS,
                "quote": "No ads on Vortex Stream, Hollow Peak Media or Dispatch Now News Network",
            },
        ],
        "audience_provider_restriction": [
            {
                "source": "pdf",
                "value": "Meridian Audience Data only, for third-party audience data",
                "quote": "may use only that provider for third-party audience data",
            }
        ],
        "existing_commitments": [],
        "buying_preferences": [
            {
                "source": "pdf",
                "value": ["Brand-safe, family-appropriate content at or below TV-PG"],
                "quote": "Brand-safe, family-appropriate content at or below a TV-PG rating",
            }
        ],
    }


def compile_client(case_name: str):
    """A ScriptedClient that answers a compile case's one model call with its canned reply."""
    from planner.model import ScriptedClient

    path = CASES_DIR.parent / "compile_cases" / case_name / "canned.json"
    return ScriptedClient([], by_output={"rule_compilation": json.loads(path.read_text())})


def scripted_client(case_name: str):
    """A ScriptedClient that answers every model call a case makes: the extraction, the
    tier extraction (derived from the extraction's budget_tiers, if any) and the audience
    mapping (if the case has one)."""
    import copy

    from planner.model import ScriptedClient

    extraction = copy.deepcopy(demo_response(case_name))
    tiers = extraction.pop("budget_tiers", [])
    replies = [extraction]
    mapping = canned_mapping(case_name)
    if mapping is not None:
        replies.append(copy.deepcopy(mapping))
    publishers_path = CASES_DIR / case_name / "canned_publishers.json"
    publishers = json.loads(publishers_path.read_text()) if publishers_path.is_file() else {"mappings": []}
    return ScriptedClient(
        replies,
        by_output={
            "tier_extraction": {"tiers": [
                {"source": c["source"], "label": c["value"]["label"],
                 "budget_usd": c["value"]["budget_usd"], "quote": c["quote"]} for c in tiers]},
            "publisher_mapping": publishers,
        },
    )
