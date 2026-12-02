"""The dummy plan: made-up numbers, but real arithmetic and real exclusion."""

from __future__ import annotations

import pytest

from planner.plan import (
    CATALOG,
    DEDUPE,
    PlanError,
    build_dummy_plan,
    plan_table_markdown,
    summary_rows,
)

RESTRICTED = ["Vortex Stream", "Hollow Peak Media", "Dispatch Now News Network"]


def values(budget=1_000_000, restricted=RESTRICTED, **extra):
    return {"budget_usd": budget, "restricted_publishers": restricted, **extra}


@pytest.mark.parametrize("budget", [1_000_000, 800_000, 333_333, 60_000, 9_999])
def test_line_budgets_add_up_exactly(budget):
    plan = build_dummy_plan(values(budget))
    assert sum(line.budget for line in plan.lines) == budget == plan.total_budget
    assert all(line.budget > 0 for line in plan.lines)


def test_restricted_publishers_are_excluded_whatever_the_casing():
    plan = build_dummy_plan(values(restricted=["vortex  STREAM", "Hollow Peak Media"]))
    names = {line.publisher for line in plan.lines}
    assert "Vortex Stream" not in names and "Hollow Peak Media" not in names
    assert set(plan.excluded) == {"Vortex Stream", "Hollow Peak Media"}


def test_with_the_sample_restrictions_exactly_the_other_publishers_remain():
    plan = build_dummy_plan(values())
    assert {line.publisher for line in plan.lines} == {
        e.name for e in CATALOG if e.name not in RESTRICTED
    }
    assert set(plan.excluded) == set(RESTRICTED)


def test_no_restrictions_means_every_publisher_is_used():
    plan = build_dummy_plan(values(restricted=[]))
    assert len(plan.lines) == len(CATALOG) and plan.excluded == ()


def test_lines_are_sorted_largest_budget_first():
    budgets = [line.budget for line in build_dummy_plan(values()).lines]
    assert budgets == sorted(budgets, reverse=True)


def test_reach_and_frequency_are_consistent():
    plan = build_dummy_plan(values())
    for line in plan.lines:
        assert line.reach == pytest.approx(line.impressions / line.frequency)
        assert 2 <= line.frequency <= 5
    summed = sum(line.reach for line in plan.lines)
    assert plan.total_reach == pytest.approx(summed * DEDUPE)
    assert max(line.reach for line in plan.lines) < plan.total_reach < summed
    assert plan.blended_frequency == pytest.approx(plan.total_impressions / plan.total_reach)


def test_deterministic():
    assert build_dummy_plan(values()) == build_dummy_plan(values())


@pytest.mark.parametrize("budget", [None, 0, -5, "a lot", True])
def test_needs_a_real_budget(budget):
    with pytest.raises(PlanError):
        build_dummy_plan(values(budget))


def test_errors_when_everything_is_excluded():
    with pytest.raises(PlanError):
        build_dummy_plan(values(restricted=[e.name for e in CATALOG]))


def test_table_has_a_total_row_and_omits_excluded_publishers():
    table = plan_table_markdown(build_dummy_plan(values()))
    assert "| **Total** |" in table and "**$1,000,000**" in table
    for name in RESTRICTED:
        assert name not in table
    assert table.count("\n") == len(build_dummy_plan(values()).lines) + 2  # header, rule, lines, total


def test_summary_rows_show_gathered_details_and_mark_gaps():
    rows = dict(
        summary_rows(
            {
                "advertiser": "Summit Ridge Outdoors",
                "budget_usd": 800000,
                "timeframe": {"start": "2027-03-01", "end": "2027-08-22"},
                "goal_metric": "reach and frequency",
                "restricted_publishers": RESTRICTED,
                "target_audience": [],
            }
        )
    )
    assert rows["Advertiser"] == "Summit Ridge Outdoors"
    assert rows["Budget"] == "$800,000"
    assert rows["Timeframe"] == "2027-03-01 to 2027-08-22"
    assert rows["Target audience"] == "not stated"
    assert "Vortex Stream" in rows["Restricted publishers"]


# ---- impressions and CPM ------------------------------------------------------


def sample_plan(budget=1_000_000):
    return build_dummy_plan({"budget_usd": budget})


@pytest.mark.parametrize("budget", [1_000_000, 250_000, 40_000])
def test_every_lines_budget_is_its_impressions_times_cpm(budget):
    for line in sample_plan(budget).lines:
        assert line.cpm > 0
        assert line.impressions * line.cpm / 1000 == pytest.approx(line.budget)


def test_total_impressions_is_the_sum_and_the_blended_cpm_is_budget_over_impressions():
    plan = sample_plan()
    assert plan.total_impressions == pytest.approx(sum(l.impressions for l in plan.lines))
    assert plan.blended_cpm == pytest.approx(plan.total_budget / plan.total_impressions * 1000)
    cpms = [l.cpm for l in plan.lines]
    assert min(cpms) <= plan.blended_cpm <= max(cpms)  # a weighted average can't leave the range


def test_the_table_shows_cpm_and_impressions_for_every_line_and_the_total():
    from planner.plan import plan_table_markdown

    plan = sample_plan()
    header, rule, *body = plan_table_markdown(plan).splitlines()
    assert "| CPM | Impressions |" in header
    assert len({row.count("|") for row in [header, rule, *body]}) == 1  # same columns in every row
    first = next(r for r in body if plan.lines[0].publisher in r)
    assert f"${plan.lines[0].cpm:,.2f}" in first
    total = body[-1]
    assert "**Total**" in total and "(blended)" in total and f"${plan.blended_cpm:,.2f}" in total


def test_a_commitment_floor_does_not_change_a_lines_cpm():
    from planner.commitments import Commitment
    from planner.rules import compose_constraints

    cm = Commitment.from_dict({"id": "c", "publisher": "Arena Live", "deal_type": "PG", "remaining_usd": 400_000,
                               "start": "2027-03-01", "end": "2027-08-22"})
    c = compose_constraints(guidelines=None, commitments=[cm])
    plan = build_dummy_plan({"budget_usd": 1_000_000}, constraints=c, commitments=c.commitments)
    base = {l.publisher: l.cpm for l in sample_plan().lines}
    assert all(l.cpm == base[l.publisher] for l in plan.lines)
    assert next(l for l in plan.lines if l.publisher == "Arena Live").impressions == pytest.approx(400_000 / 34.0 * 1000)
