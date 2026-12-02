"""Agency rules: the fixture and service, bundle loading, composition with brand
guidelines, and the checks tagged to the load_agency_rules task.

Agency rules reuse the guideline rule format, so composition follows the same laws:
exclusions union, hard provider allow-lists intersect, hard can't be overridden."""

from __future__ import annotations

import copy

import pytest

from planner.agency import AgencyRuleSet
from planner.cases import CASES_DIR, load_case
from planner.checks import Check, checks_for, run_case
from planner.context import AGENCY_RULES_UNAVAILABLE, build_context
from planner.demo import canned_mapping, demo_response
from planner.model import ScriptedClient
from planner.plan import build_dummy_plan
from planner.rules import BLOCKER, INFO, WARNING, compose_constraints, validate_plan
from planner.schema import parse_extraction
from planner.services import FakeAgencyRules, FakeGuidelines, ServiceUnavailable

AGENCY = "agy_peak_media"
ADVERTISER = {"advertiser_id": "adv_summit_ridge", "agency_id": AGENCY, "name": "Summit Ridge Outdoors"}


@pytest.fixture(scope="module")
def rules() -> AgencyRuleSet:
    return FakeAgencyRules().get(AGENCY)


@pytest.fixture(scope="module")
def guidelines():
    return FakeGuidelines().get("adv_summit_ridge")


# ---- the fixture and service -------------------------------------------------


def test_the_fixture_loads_with_hard_and_soft_rules(rules):
    assert rules.agency_id == AGENCY and len(rules.rules) == 3
    assert {r.strength for r in rules.rules} == {"hard", "soft"}
    assert rules.rules_of("publisher_exclusion", "hard")[0].values == ("Arena Live",)


def test_an_unknown_agency_has_no_rules_on_file():
    assert FakeAgencyRules().get("agy_nobody") is None


def test_a_down_store_is_service_unavailable():
    with pytest.raises(ServiceUnavailable):
        FakeAgencyRules(fail=True).get(AGENCY)


def test_a_malformed_rules_file_is_service_unavailable(tmp_path):
    (tmp_path / "agy_bad").mkdir()
    (tmp_path / "agy_bad" / "rules.json").write_text('{"agency_id": "agy_bad"}')
    with pytest.raises(ServiceUnavailable):
        FakeAgencyRules(root=tmp_path).get("agy_bad")


# ---- loading into the bundle -------------------------------------------------


def test_the_bundle_loads_rules_for_the_advertisers_agency(rules):
    bundle = build_context("hello", advertiser=ADVERTISER, agency_store=FakeAgencyRules())
    assert bundle.agency_rules == rules and bundle.warnings == ()


def test_an_advertiser_without_an_agency_has_none_and_no_warning():
    direct = {"advertiser_id": "adv_summit_ridge", "name": "Summit Ridge Outdoors"}
    bundle = build_context("hello", advertiser=direct, agency_store=FakeAgencyRules())
    assert bundle.agency_rules is None and bundle.warnings == ()


def test_an_agency_with_no_rules_on_file_is_not_a_warning():
    adv = {**ADVERTISER, "agency_id": "agy_harbor_digital"}
    bundle = build_context("hello", advertiser=adv, agency_store=FakeAgencyRules())
    assert bundle.agency_rules is None and bundle.warnings == ()


def test_an_outage_is_a_warning_not_a_failure():
    bundle = build_context("hello", advertiser=ADVERTISER, agency_store=FakeAgencyRules(fail=True))
    assert bundle.agency_rules is None and bundle.warnings == (AGENCY_RULES_UNAVAILABLE,)


# ---- composition -------------------------------------------------------------


def test_agency_rules_add_their_own_exclusions(rules):
    c = compose_constraints(guidelines=None, agency_rules=rules)
    by_name = {e.publisher: e for e in c.exclusions}
    assert by_name["Arena Live"].strength == "hard" and by_name["Arena Live"].sources == ("agency rules §1",)
    assert by_name["Shoppable CTV Exchange"].strength == "soft"


def test_exclusions_from_both_rule_sets_union(rules, guidelines):
    c = compose_constraints(guidelines=guidelines, agency_rules=rules)
    names = {e.publisher for e in c.exclusions}
    assert {"Vortex Stream", "Hollow Peak Media", "Arena Live", "Open Road Channels"} <= names


def test_a_publisher_excluded_by_both_cites_both_and_the_strongest_wins(guidelines):
    soft_agency = AgencyRuleSet.from_dict({
        "agency_id": "x", "document": {"name": "n", "version": "1"},
        "rules": [{"id": "a", "type": "publisher_exclusion", "strength": "hard",
                   "values": ["Open Road Channels"], "quote": "q", "section": "9"}]})
    c = compose_constraints(guidelines=guidelines, agency_rules=soft_agency)
    entry = next(e for e in c.exclusions if e.publisher == "Open Road Channels")
    assert entry.strength == "hard"  # soft in the guidelines, hard at the agency
    assert set(entry.sources) == {"brand guidelines §1.2", "agency rules §9"}


def test_a_hard_agency_rule_cannot_be_overridden(rules):
    c = compose_constraints(guidelines=None, agency_rules=rules, overrides=["Arena Live"])
    assert "arena live" in c.enforced_names()


def test_a_soft_agency_rule_can_be_overridden_with_a_warning(rules):
    c = compose_constraints(guidelines=None, agency_rules=rules, overrides=["Shoppable CTV Exchange"])
    assert "shoppable ctv exchange" not in c.enforced_names()
    assert any(n.code == "soft_rule_overridden" and "agency rules §2" in n.text for n in c.notices)


def test_provider_allow_lists_intersect_across_rule_sets(rules, guidelines):
    # agency: Meridian + Halcyon; guidelines: Meridian only
    c = compose_constraints(guidelines=guidelines, agency_rules=rules)
    assert c.allowed_providers == ("Meridian Audience Data",)


def test_the_agency_list_alone_applies_without_guidelines(rules):
    c = compose_constraints(guidelines=None, agency_rules=rules)
    assert c.allowed_providers == ("Meridian Audience Data", "Halcyon Data")


def test_disjoint_agency_and_guideline_lists_are_a_blocker(rules):
    other = AgencyRuleSet.from_dict({
        "agency_id": "x", "document": {"name": "n", "version": "1"},
        "rules": [{"id": "a", "type": "audience_provider_allow", "strength": "hard",
                   "values": ["Brightline Insights"], "quote": "q", "section": "4"}]})
    c = compose_constraints(guidelines=FakeGuidelines().get("adv_summit_ridge"), agency_rules=other)
    assert c.allowed_providers == () and [n.code for n in c.blockers] == ["provider_allowlists_disjoint"]


def test_the_narrowed_notice_names_every_contributing_rule_set(rules, guidelines):
    c = compose_constraints(guidelines=guidelines, agency_rules=rules,
                            user_allowed_providers=["Meridian Audience Data", "Brightline Insights"])
    text = next(n.text for n in c.notices if n.code == "provider_narrowed")
    assert text.startswith("Brand guidelines and agency rules allow only Meridian Audience Data")


def test_a_commitment_on_an_agency_hard_excluded_publisher_blocks_the_plan(rules):
    from planner.commitments import Commitment

    cm = Commitment.from_dict({"id": "c", "publisher": "Arena Live", "deal_type": "PG", "remaining_usd": 5000,
                               "start": "2027-03-01", "end": "2027-06-30"})
    c = compose_constraints(guidelines=None, agency_rules=rules, commitments=[cm])
    assert [n.code for n in c.blockers] == ["commitment_vs_hard_exclusion"]
    assert "agency rules §1" in c.blockers[0].text


def test_a_plan_cannot_ship_an_agency_excluded_publisher(rules):
    c = compose_constraints(guidelines=None, agency_rules=rules)
    plan = build_dummy_plan({"budget_usd": 1_000_000}, constraints=c)
    assert "Arena Live" not in {line.publisher for line in plan.lines}
    assert validate_plan(plan, c) == []
    plan_without_rules = build_dummy_plan({"budget_usd": 1_000_000})  # ignores the agency
    violations = validate_plan(plan_without_rules, c)
    assert {v.publisher for v in violations} == {"Arena Live", "Shoppable CTV Exchange"}


# ---- checks tagged to the task -----------------------------------------------


def results(name: str) -> list[Check]:
    case = load_case(CASES_DIR / name)
    return checks_for(case, parse_extraction(copy.deepcopy(demo_response(name))))


def agency_checks(checks: list[Check]) -> list[Check]:
    return [c for c in checks if c.task == "load_agency_rules"]


def test_the_load_agency_rules_check_passes_with_and_without_rules():
    for name in ("summit_ridge_clean", "chat_no_guidelines_on_file"):
        mine = agency_checks(results(name))
        assert len(mine) == 1 and mine[0].passed, (name, mine)


def test_the_check_fails_when_rules_should_load_but_silently_did_not():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    object.__setattr__(case.bundle, "agency_rules", None)  # lost, with no warning
    mine = agency_checks(checks_for(case, parse_extraction(copy.deepcopy(demo_response(case.name)))))
    assert [c.passed for c in mine] == [False]


def test_the_check_fails_when_the_wrong_agencys_rules_loaded():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    wrong = AgencyRuleSet.from_dict({"agency_id": "agy_someone_else", "document": {"name": "n", "version": "1"},
                                     "rules": []})
    object.__setattr__(case.bundle, "agency_rules", wrong)
    mine = agency_checks(checks_for(case, parse_extraction(copy.deepcopy(demo_response(case.name)))))
    assert [c.passed for c in mine] == [False]


def test_an_outage_with_a_warning_counts_as_explained():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    object.__setattr__(case.bundle, "agency_rules", None)
    object.__setattr__(case.bundle, "warnings", (AGENCY_RULES_UNAVAILABLE,))
    mine = agency_checks(checks_for(case, parse_extraction(copy.deepcopy(demo_response(case.name)))))
    assert [c.passed for c in mine] == [True]


def test_the_whole_run_passes_with_agency_rules_in_play():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    replies = [copy.deepcopy(demo_response(case.name)), copy.deepcopy(canned_mapping(case.name))]
    checks = run_case(case, ScriptedClient(replies))
    assert all(c.passed for c in checks), [c for c in checks if not c.passed]
