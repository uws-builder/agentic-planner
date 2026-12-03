"""Commitments as budget floors, and the Guaranteed buying-model column.

A commitment says "give this publisher at least this much". It is a minimum, not a limit:
the plan may give the publisher more and is not restricted to publishers we have deals
with. Planted faults prove the validator and the checks can actually fail."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from planner.commitments import Commitment, active_in, floors_for, timeframe_dates
from planner.plan import PlanError, allocate, build_dummy_plan, plan_table_markdown
from planner.rules import BLOCKER, compose_constraints, validate_plan
from planner.services import FakeCommitments, FakeGuidelines

APP = str(Path(__file__).resolve().parent.parent / "src" / "planner" / "ui" / "streamlit_app.py")
TIMEFRAME = {"start": "2027-03-01", "end": "2027-08-22"}


EVALS_TABS = {"By task", "Every check", "What it expects"}  # the collapsed evals panel's own tabs


def plan_tabs(at):
    return [t for t in at.tabs if t.label not in EVALS_TABS]


def cm(publisher, amount, deal="PG", id="c", start="2027-03-01", end="2027-08-22"):
    return Commitment.from_dict({"id": id, "publisher": publisher, "deal_type": deal,
                                 "remaining_usd": amount, "start": start, "end": end})


def line(plan, name):
    return next(l for l in plan.lines if l.publisher == name)


def plan_with(commitments, budget=1_000_000, **kw):
    constraints = compose_constraints(guidelines=None, commitments=commitments)
    return build_dummy_plan({"budget_usd": budget}, constraints=constraints,
                            commitments=constraints.commitments, **kw), constraints


# ---- floors ------------------------------------------------------------------


def test_floors_add_up_per_publisher_across_deal_types():
    floors = floors_for([cm("Northlight Streaming", 100_000, "PG", "a"),
                         cm("northlight streaming", 50_000, "DIO", "b"),
                         cm("TrailCast FAST", 80_000, "DIO", "c")])
    by_name = {f.publisher: f for f in floors}
    assert by_name["Northlight Streaming"].amount == 150_000
    assert by_name["Northlight Streaming"].deal_types == ("DIO", "PG")
    assert len(floors) == 2


# ---- the allocator -----------------------------------------------------------


def test_with_no_floors_the_split_is_purely_by_weight():
    out = allocate(1000, [1.0, 3.0], [0.0, 0.0])
    assert out == pytest.approx([250.0, 750.0])


def test_a_floor_above_the_weighted_share_pins_the_line_and_the_rest_resplits():
    out = allocate(1000, [1.0, 1.0, 2.0], [400.0, 0.0, 0.0])  # weighted share of line 0 is 250
    assert out[0] == 400.0
    assert out[1] == pytest.approx(200.0) and out[2] == pytest.approx(400.0)
    assert sum(out) == pytest.approx(1000)


def test_a_floor_below_the_weighted_share_changes_nothing():
    assert allocate(1000, [1.0, 1.0], [100.0, 0.0]) == pytest.approx([500.0, 500.0])


def test_several_floors_can_pin_one_after_another():
    out = allocate(1000, [1.0, 1.0, 1.0], [450.0, 400.0, 0.0])
    assert out[0] == 450.0 and out[1] == 400.0 and out[2] == pytest.approx(150.0)


# ---- the plan ----------------------------------------------------------------


@pytest.mark.parametrize("budget", [1_000_000, 500_000, 333_333, 250_000])
def test_every_commitment_is_met_as_a_minimum_and_the_plan_adds_up(budget):
    commitments = [cm("Northlight Streaming", 150_000), cm("TrailCast FAST", 80_000, "DIO", "d")]
    plan, constraints = plan_with(commitments, budget)
    assert sum(l.budget for l in plan.lines) == plan.total_budget == budget
    assert line(plan, "Northlight Streaming").budget >= 150_000
    assert line(plan, "TrailCast FAST").budget >= 80_000
    assert validate_plan(plan, constraints) == []


def test_a_commitment_is_a_floor_not_a_cap():
    plan, _ = plan_with([cm("Northlight Streaming", 10_000)])
    assert line(plan, "Northlight Streaming").budget > 10_000  # its weighted share is far larger


def test_the_plan_is_not_limited_to_publishers_we_have_deals_with():
    plan, _ = plan_with([cm("Northlight Streaming", 150_000)])
    assert len(plan.lines) > 1 and any(not l.committed for l in plan.lines)


def test_a_big_floor_pins_the_line_at_exactly_the_floor_and_the_rest_adds_up():
    plan, _ = plan_with([cm("Arena Live", 400_000)], 1_000_000)
    assert line(plan, "Arena Live").budget == 400_000
    assert sum(l.budget for l in plan.lines) == 1_000_000


def test_without_commitments_the_plan_is_unchanged():
    plain = build_dummy_plan({"budget_usd": 1_000_000})
    same, _ = plan_with([])
    assert [(l.publisher, l.budget) for l in plain.lines] == [(l.publisher, l.budget) for l in same.lines]


def test_floors_that_cannot_fit_the_budget_are_an_error():
    with pytest.raises(PlanError, match="more than the"):
        plan_with([cm("Northlight Streaming", 700_000), cm("TrailCast FAST", 400_000, "DIO", "d")])


def test_a_soft_excluded_publisher_with_a_commitment_is_included_at_its_floor():
    guidelines = FakeGuidelines().get("adv_summit_ridge")
    constraints = compose_constraints(guidelines=guidelines, commitments=[cm("Open Road Channels", 90_000)])
    plan = build_dummy_plan({"budget_usd": 1_000_000}, constraints=constraints, commitments=constraints.commitments)
    assert line(plan, "Open Road Channels").budget >= 90_000


def test_a_commitment_we_cannot_place_is_reported_not_dropped():
    plan, constraints = plan_with([cm("Some Unknown Network", 50_000)])
    assert plan.unplaced == ("Some Unknown Network",)
    assert validate_plan(plan, constraints) == []  # reported, so not a violation


# ---- the budget blocker ------------------------------------------------------


def test_floors_over_the_budget_are_a_blocker():
    c = compose_constraints(guidelines=None, commitments=[cm("Northlight Streaming", 700_000),
                                                         cm("TrailCast FAST", 400_000, "DIO", "d")],
                            budget=1_000_000)
    assert [n.code for n in c.blockers] == ["commitments_exceed_budget"]
    assert "$1,100,000" in c.blockers[0].text and "$1,000,000" in c.blockers[0].text


def test_floors_within_the_budget_or_with_no_budget_are_not():
    cs = [cm("Northlight Streaming", 150_000)]
    assert compose_constraints(guidelines=None, commitments=cs, budget=1_000_000).blockers == []
    assert compose_constraints(guidelines=None, commitments=cs, budget=None).blockers == []


# ---- the validator: planted faults -------------------------------------------


def test_the_validator_catches_a_line_below_its_floor():
    plan, constraints = plan_with([cm("Northlight Streaming", 150_000)])
    lines = tuple(dataclasses.replace(l, budget=100_000) if l.publisher == "Northlight Streaming" else l
                  for l in plan.lines)
    violations = validate_plan(dataclasses.replace(plan, lines=lines), constraints)
    assert [v.publisher for v in violations] == ["Northlight Streaming"]
    assert "only $100,000" in violations[0].reason


def test_the_validator_catches_a_committed_publisher_missing_from_the_plan():
    plan, constraints = plan_with([cm("Northlight Streaming", 150_000)])
    lines = tuple(l for l in plan.lines if l.publisher != "Northlight Streaming")
    violations = validate_plan(dataclasses.replace(plan, lines=lines), constraints)
    assert "not in the plan" in violations[0].reason


# ---- the Guaranteed column ---------------------------------------------------


def test_every_line_is_labeled_guaranteed():
    plan, _ = plan_with([cm("Northlight Streaming", 150_000)])
    assert {l.buying_model for l in plan.lines} == {"Guaranteed"}


def test_the_table_has_the_column_and_notes_committed_lines():
    commitments = [cm("Northlight Streaming", 150_000, "PG"), cm("TrailCast FAST", 80_000, "DIO", "d")]
    plan, _ = plan_with(commitments)
    table = plan_table_markdown(plan)
    header, rule, *body = table.splitlines()
    assert "Buying model" in header
    assert len({row.count("|") for row in table.splitlines()}) == 1  # every row has the same columns
    assert any("| Northlight Streaming |" in r and "Guaranteed (PG, $150,000 committed)" in r for r in body)
    assert any("| TrailCast FAST |" in r and "Guaranteed (DIO, $80,000 committed)" in r for r in body)
    uncommitted = [r for r in body if "committed" not in r and "**Total**" not in r]
    assert uncommitted and all("| Guaranteed |" in r for r in uncommitted)


# ---- the UI ------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")


def open_case(name="summit_ridge_clean") -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.selectbox(key="case_name").select(name).run()
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    return at


def page(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [w.value for w in at.warning] + [e.value for e in at.error] + [t.label for t in plan_tabs(at)]
    return "\n".join(parts)


def to_plan(at: AppTest) -> AppTest:
    if "choice_goal_metric" in {r.key for r in at.radio}:  # the clean case still asks for one goal
        goal = at.radio(key="choice_goal_metric")
        goal.set_value(goal.options[0]).run()
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    return at


def tables(at: AppTest) -> list[str]:
    return [m.value for m in at.markdown if "| Publisher |" in m.value]


def test_the_plan_screen_shows_guaranteed_and_the_commitments_it_honors():
    at = to_plan(open_case())
    table = tables(at)[0]
    assert "Buying model" in table
    assert "Guaranteed (PG, $150,000 committed)" in table and "Guaranteed (DIO, $80,000 committed)" in table
    assert "Existing commitments are minimums, not limits" in page(at)
    assert "Northlight Streaming gets at least $150,000" in page(at)


def test_a_commitment_outside_the_timeframe_is_not_a_floor():
    at = to_plan(open_case())
    assert "Arena Live" not in tables(at)[0]  # its commitment ended before the flight, and the agency excludes it


def test_floors_over_the_budget_block_the_plan_on_the_verify_screen(monkeypatch):
    monkeypatch.setattr(FakeCommitments, "get", lambda self, advertiser_id: [cm("Northlight Streaming", 2_000_000)])
    at = open_case()
    assert "more than the $1,000,000 budget" in page(at)
    assert at.button(key="create_plan").disabled


def test_a_budget_option_below_the_floors_is_flagged_and_skipped_while_others_are_planned(monkeypatch):
    monkeypatch.setattr(FakeCommitments, "get", lambda self, advertiser_id: [cm("Northlight Streaming", 500_000)])
    at = open_case("chat_budget_tiers")
    assert "Lower: $400,000 is below your existing commitments ($500,000)" in page(at)
    to_plan(at)
    assert "Lower: $400,000: Your existing commitments add up to $500,000" in page(at)
    assert [t.label for t in plan_tabs(at)] == ["Middle: $600,000", "Higher: $800,000"]
