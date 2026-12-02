"""The task registry, the task-tagged checks, and the grid.

Passing checks on the perfect canned reply prove the wiring. The negative controls
matter more: each plants one specific fault and asserts the right task fails, so a check
that can never fail would be caught here.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import pytest

from planner.cases import Case, load_case, CASES_DIR
from planner.checks import (
    Check,
    checks_for,
    failures,
    format_grid,
    run_case,
    task_result,
    uncovered_tasks,
)
from planner.demo import DEMO_CASES, demo_response
from planner.model import ScriptedClient
from planner.schema import parse_extraction
from planner.tasks import PHASES_IN_ORDER, TASK_IDS, TASKS

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(params=DEMO_CASES)
def case(request) -> Case:
    return load_case(CASES_DIR / request.param)


def results_for(case: Case, response: dict) -> list[Check]:
    return checks_for(case, parse_extraction(copy.deepcopy(response)))


def failed_tasks(checks: list[Check]) -> set[str]:
    return {c.task for c in checks if not c.passed}


# ---- registry ----------------------------------------------------------------


def test_task_ids_and_names_are_unique():
    assert len(set(TASK_IDS)) == len(TASK_IDS) == 14
    assert len({t.name for t in TASKS}) == len(TASKS)


def test_every_task_has_a_known_phase():
    assert {t.phase for t in TASKS} <= set(PHASES_IN_ORDER)


def test_every_check_is_tagged_with_a_real_task(case):
    checks = results_for(case, demo_response(case.name))
    assert {c.task for c in checks} <= set(TASK_IDS)


# ---- the perfect reply -------------------------------------------------------


def test_a_perfect_reply_passes_every_check(case):
    checks = results_for(case, demo_response(case.name))
    assert checks and all(c.passed for c in checks), [c for c in checks if not c.passed]


def test_uncovered_tasks_are_the_ones_not_built_yet(case):
    results = {case.name: results_for(case, demo_response(case.name))}
    assert set(uncovered_tasks(results)) == {"load_agency_rules", "map_audience", "identify_tiers"}


# ---- negative controls: one planted fault, the right task fails --------------


def test_a_made_up_quote_fails_extraction():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    bad = demo_response(case.name)
    bad["budget_usd"][0]["quote"] = "a budget the user never said"
    assert "extract_candidates" in failed_tasks(results_for(case, bad))


def test_a_wrong_budget_fails_only_the_budget_task():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    bad = demo_response(case.name)
    for c in bad["budget_usd"]:
        c["value"] = 750000
    assert failed_tasks(results_for(case, bad)) == {"resolve_budget"}


def test_missing_a_restricted_publisher_fails_extraction():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    bad = demo_response(case.name)
    bad["restricted_publishers"] = bad["restricted_publishers"][:1]  # only the chat's one
    assert "extract_candidates" in failed_tasks(results_for(case, bad))


def test_silently_dropping_a_conflicting_source_fails_reconcile():
    case = load_case(CASES_DIR / "summit_ridge_budget_conflict")
    bad = demo_response(case.name)
    bad["budget_usd"] = bad["budget_usd"][1:]  # the model "resolved" the conflict itself
    failed = failed_tasks(results_for(case, bad))
    assert "reconcile_candidates" in failed


def test_a_failed_model_call_is_a_failed_check_not_a_crash():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    checks = run_case(case, ScriptedClient([]))  # no reply left: the call raises
    failed = [c for c in checks if not c.passed]
    assert [c.task for c in failed] == ["extract_candidates"]
    assert "ModelCallError" in failed[0].detail


# ---- grid --------------------------------------------------------------------


def test_the_grid_lists_every_task_and_marks_gaps():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    grid = format_grid({case.name: results_for(case, demo_response(case.name))})
    for task in TASKS:
        assert task.name in grid
    assert "Covered: 11 of 14 tasks." in grid
    assert "Not covered yet:" in grid


def test_a_failing_check_shows_as_FAIL_and_is_listed():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    bad = demo_response(case.name)
    for c in bad["budget_usd"]:
        c["value"] = 750000
    results = {case.name: results_for(case, bad)}
    assert task_result(results[case.name], "resolve_budget") == (0, 1)
    assert "FAIL 0/1" in format_grid(results)
    assert any("Resolve the budget" in line for line in failures(results))


def test_the_runner_script_exits_zero_on_the_free_run():
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_evals.py")],
        capture_output=True, text=True, cwd=ROOT,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Covered: 11 of 14 tasks." in out.stdout
