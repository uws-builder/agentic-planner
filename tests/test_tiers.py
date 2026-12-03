"""Budget tiers: schema, reconcile, the checks tagged to identify_tiers, and the UI flow
(pick which options to plan, one plan each).

Planted faults prove the checks can fail: an invented tier, a missed tier, and a tier
reported as the single budget."""

from __future__ import annotations

import copy

import pytest
from streamlit.testing.v1 import AppTest

from planner.cases import CASES_DIR, load_case
from planner.checks import Check, checks_for
from planner.demo import demo_response
from planner.schema import SchemaError, parse_extraction
from planner.summarize import format_value, reconcile, render_summary

CASE = "chat_budget_tiers"
APP = str(__import__("pathlib").Path(__file__).resolve().parent.parent / "src/planner/ui/streamlit_app.py")


EVALS_TABS = {"By task", "Every check", "What it expects"}  # the collapsed evals panel's own tabs


def plan_tabs(at):
    return [t for t in at.tabs if t.label not in EVALS_TABS]


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")


def results(response: dict) -> list[Check]:
    return checks_for(load_case(CASES_DIR / CASE), parse_extraction(copy.deepcopy(response)))


def failed(checks: list[Check]) -> set[tuple[str, str]]:
    return {(c.task, c.name) for c in checks if not c.passed}


# ---- schema and reconcile ----------------------------------------------------


def tier_reply(*tiers) -> dict:
    """A full extraction whose budget_tiers are the given (label, amount) pairs."""
    r = demo_response(CASE)
    quote = r["budget_tiers"][0]["quote"]
    r["budget_tiers"] = [{"source": "chat", "quote": quote, "value": {"label": l, "budget_usd": a}}
                         for l, a in tiers]
    return r


@pytest.mark.parametrize("bad", [
    {"label": "", "budget_usd": 1},
    {"label": "x", "budget_usd": 0},
    {"label": "x", "budget_usd": "a lot"},
    {"label": "x"},
    {"label": "x", "budget_usd": 5, "extra": 1},
    [{"label": "x", "budget_usd": 5}],  # one tier per candidate, not a list
    "Lower | 400000",
])
def test_the_extraction_schema_rejects_malformed_tiers(bad):
    r = demo_response(CASE)
    r["budget_tiers"][0]["value"] = bad
    with pytest.raises(SchemaError):
        parse_extraction(r)


def test_the_main_model_schema_leaves_tiers_to_their_own_call():
    """The API rejects the whole request when the schema is too big ("compiled grammar too
    large"), and a tenth field in this schema tipped it over. A live run found that, which
    scripted tests can't. This pins the fix: tiers are not in the main output schema."""
    from planner.schema import FIELDS, output_schema

    props = output_schema()["properties"]
    assert "budget_tiers" not in props and len(props) == len(FIELDS) - 1 == 9
    assert "budget_tiers" not in output_schema()["required"]


def test_tiers_merge_across_sources_and_dedupe_by_content():
    r = demo_response(CASE)
    r["budget_tiers"].append({"source": "advertiser_record", "quote": "q",
                              "value": {"label": "LOWER", "budget_usd": 400000}})
    value = reconcile(parse_extraction(r))["budget_tiers"].value
    assert len(value) == 3  # the repeated tier (different casing) is not counted twice


def test_tiers_are_readable_in_the_summary():
    text = render_summary(reconcile(parse_extraction(demo_response(CASE))))
    assert "Budget tiers: Lower: $400,000; Middle: $600,000; Higher: $800,000" in text
    assert "Budget: not stated" in text


def test_format_value_for_tiers():
    assert format_value("budget_tiers", [{"label": "A", "budget_usd": 1500}]) == "A: $1,500"


# ---- checks ------------------------------------------------------------------


def test_the_perfect_reply_passes_every_tier_check():
    checks = results(demo_response(CASE))
    mine = [c for c in checks if c.task == "identify_tiers"]
    assert len(mine) == 2 and all(c.passed for c in mine)


def test_an_invented_tier_fails():
    r = tier_reply(("Lower", 400000), ("Middle", 600000), ("Higher", 800000), ("Top", 1000000))
    assert ("identify_tiers", "tier amounts match expected (none invented, none missed)") in failed(results(r))


def test_a_missed_tier_fails():
    r = tier_reply(("Lower", 400000), ("Higher", 800000))
    assert ("identify_tiers", "tier amounts match expected (none invented, none missed)") in failed(results(r))


def test_a_tier_reported_as_the_budget_fails_the_budget_task():
    r = demo_response(CASE)
    r["budget_usd"] = [{"source": "chat", "value": 400000, "quote": "$400,000"}]
    assert ("resolve_budget", "budget_usd matches expected") in failed(results(r))


def test_tiers_where_none_were_offered_fail_on_a_single_budget_case():
    case = load_case(CASES_DIR / "chat_only_complete")
    r = demo_response("chat_only_complete")
    r["budget_tiers"] = [{"source": "chat", "quote": "$600,000",
                          "value": {"label": "Only", "budget_usd": 600000}}]
    checks = checks_for(case, parse_extraction(r))
    assert ("identify_tiers", "tier amounts match expected (none invented, none missed)") in failed(checks)


# ---- the UI ------------------------------------------------------------------


def open_case(name: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.selectbox(key="case_name").select(name).run()
    assert not at.exception, at.exception
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    return at


def text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption] + [w.value for w in at.warning]
    parts += [t.label for t in plan_tabs(at)]
    return "\n".join(parts)


def test_demo_mode_lists_every_case_with_a_canned_reply():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    options = at.selectbox(key="case_name").options
    assert options[:2] == ["summit_ridge_clean", "summit_ridge_budget_conflict"]
    assert {CASE, "chat_missing_budget", "chat_two_goals", "chat_no_guidelines_on_file"} <= set(options)


def test_verify_offers_every_tier_preselected():
    at = open_case(CASE)
    assert "Budget options" in text(at)
    picker = at.multiselect(key="tiers_choice")
    assert len(picker.options) == 3 and len(picker.value) == 3
    assert not at.button(key="create_plan").disabled  # budget is missing, but the tiers stand in


def test_the_plan_screen_has_one_plan_per_picked_tier_each_with_its_own_total():
    at = open_case(CASE)
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    assert [t.label for t in plan_tabs(at)] == ["Lower: $400,000", "Middle: $600,000", "Higher: $800,000"]
    tables = [m.value for m in at.markdown if "| Publisher" in m.value or "Total" in m.value]
    for amount in ("$400,000", "$600,000", "$800,000"):
        assert any(amount in t for t in tables), amount
    # the rules apply to every scenario
    assert not any("Hollow Peak Media |" in t for t in tables)
    assert not any("Arena Live |" in t for t in tables)


def test_picking_one_tier_gives_a_single_plan_without_tabs():
    at = open_case(CASE)
    at.multiselect(key="tiers_choice").set_value(["Middle: $600,000"]).run()
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    assert len(plan_tabs(at)) == 0
    assert any("$600,000" in m.value for m in at.markdown)


def test_picking_no_tier_blocks_the_plan():
    at = open_case(CASE)
    at.multiselect(key="tiers_choice").set_value([]).run()
    assert at.button(key="create_plan").disabled
    assert "Pick at least one budget option" in text(at)


def test_the_tier_choice_survives_going_back_and_forward():
    at = open_case(CASE)
    at.multiselect(key="tiers_choice").set_value(["Higher: $800,000"]).run()
    at.button(key="create_plan").click().run()
    at.button(key="back_to_verify").click().run()
    assert at.multiselect(key="tiers_choice").value == ["Higher: $800,000"]


def test_no_budget_and_no_tiers_blocks_the_plan_with_an_explanation():
    at = open_case("chat_missing_budget")
    assert at.button(key="create_plan").disabled
    assert "I still need a budget" in text(at)


def test_a_single_budget_case_shows_no_tier_picker():
    at = open_case("chat_only_complete")
    assert "Budget options" not in text(at)


# ---- the separate tier call -----------------------------------------------------


def tier_client(tiers: list[dict], extraction: dict | None = None):
    from planner.model import ScriptedClient

    return ScriptedClient([extraction or demo_response("chat_only_complete")],
                          by_output={"tier_extraction": {"tiers": tiers}})


def test_extract_intent_makes_a_second_call_for_tiers_and_merges_the_result():
    from planner.summarize import extract_intent

    case = load_case(CASES_DIR / CASE)
    tiers = [{"source": "chat", "label": "Lower", "budget_usd": 400000, "quote": "$400,000"},
             {"source": "chat", "label": "Higher", "budget_usd": 800000, "quote": "$800,000"}]
    client = tier_client(tiers)
    extraction = extract_intent(case.bundle, client)
    assert [c["output"] for c in client.calls] == ["intent_extraction", "tier_extraction"]
    assert [c.value for c in extraction["budget_tiers"]] == [
        {"label": "Lower", "budget_usd": 400000}, {"label": "Higher", "budget_usd": 800000}]
    assert extraction["budget_tiers"][0].quote == "$400,000" and extraction["budget_tiers"][0].source == "chat"


def test_the_tier_call_reads_the_same_labeled_sources():
    from planner.summarize import extract_intent

    case = load_case(CASES_DIR / CASE)
    client = tier_client([])
    extract_intent(case.bundle, client)
    assert client.calls[1]["user"] == client.calls[0]["user"] == case.bundle.to_prompt_text()
    assert "NOT a tier" in client.calls[1]["system"]


def test_no_tiers_is_an_empty_list_not_an_error():
    from planner.summarize import extract_intent

    case = load_case(CASES_DIR / "chat_only_complete")
    assert extract_intent(case.bundle, tier_client([]))["budget_tiers"] == []


@pytest.mark.parametrize("bad", [
    {"source": "email", "label": "x", "budget_usd": 5, "quote": "q"},
    {"source": "chat", "label": " ", "budget_usd": 5, "quote": "q"},
    {"source": "chat", "label": "x", "budget_usd": 0, "quote": "q"},
    {"source": "chat", "label": "x", "budget_usd": True, "quote": "q"},
    {"source": "chat", "label": "x", "budget_usd": 5, "quote": ""},
    {"source": "chat", "label": "x", "budget_usd": 5},
])
def test_a_malformed_tier_reply_is_a_schema_error(bad):
    from planner.summarize import extract_intent

    case = load_case(CASES_DIR / CASE)
    with pytest.raises(SchemaError):
        extract_intent(case.bundle, tier_client([bad]))


def test_a_fabricated_tier_quote_is_caught_by_the_quote_check():
    from planner.summarize import check_quotes, extract_intent

    case = load_case(CASES_DIR / CASE)
    client = tier_client([{"source": "chat", "label": "Top", "budget_usd": 1_000_000,
                           "quote": "a million dollar option nobody mentioned"}])
    problems = check_quotes(extract_intent(case.bundle, client), case.bundle)
    assert [(p.field, p.reason) for p in problems] == [("budget_tiers", "quote not found in source")]


def test_a_failing_tier_call_is_an_error_not_silently_no_tiers():
    from planner.model import ModelCallError, ScriptedClient
    from planner.summarize import extract_intent

    class TierCallDown(ScriptedClient):
        def call_json(self, system, user, spec):
            if spec.name == "tier_extraction":
                raise ModelCallError("tier call failed")
            return super().call_json(system, user, spec)

    case = load_case(CASES_DIR / CASE)
    with pytest.raises(ModelCallError):
        extract_intent(case.bundle, TierCallDown([demo_response("chat_only_complete")]))


def test_the_scripted_helper_answers_the_tier_call_from_the_cases_tiers():
    from planner.demo import scripted_client
    from planner.summarize import extract_intent

    case = load_case(CASES_DIR / CASE)
    extraction = extract_intent(case.bundle, scripted_client(CASE))
    assert [c.value["budget_usd"] for c in extraction["budget_tiers"]] == [400000, 600000, 800000]
