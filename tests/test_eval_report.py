"""The evals the UI shows: the same checks as the eval grid, laid out to read."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from planner.cases import CASES_DIR, discover_case_dirs, load_case
from planner.checks import Check, failures, run_case
from planner.demo import has_canned, scripted_client
from planner.eval_report import check_rows, expected_for_display, free_eval, graded_by, summary, task_rows
from planner.tasks import TASKS

APP = str(Path(__file__).resolve().parent.parent / "src" / "planner" / "ui" / "streamlit_app.py")


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")


def case(name="summit_ridge_clean"):
    return load_case(CASES_DIR / name)


def test_the_free_eval_is_the_same_checks_the_grid_runs():
    c = case()
    assert free_eval(c) == run_case(c, scripted_client(c.name))


def test_every_case_with_saved_replies_passes_its_free_eval():
    for d in discover_case_dirs():
        if has_canned(d.name):
            c = load_case(d)
            assert not failures({c.name: free_eval(c)}), c.name


def test_a_case_without_saved_replies_has_no_free_eval():
    names = [d.name for d in discover_case_dirs() if not has_canned(d.name)]
    for name in names:
        assert free_eval(case(name)) is None


def test_task_rows_list_every_task_in_the_docs_order():
    rows = task_rows(free_eval(case()))
    assert [r.task_id for r in rows] == [t.id for t in TASKS]


def test_a_task_the_case_does_not_check_says_so():
    rows = {r.task_id: r for r in task_rows([Check("read_rfp", "x", True)])}
    assert rows["read_rfp"].result == "pass 1/1"
    assert rows["map_audience"].result == "not checked here"


def test_a_failing_task_is_labeled_fail_with_its_counts():
    rows = {r.task_id: r for r in task_rows([Check("read_rfp", "a", True), Check("read_rfp", "b", False, "why")])}
    assert rows["read_rfp"].result == "FAIL 1/2"


def test_check_rows_carry_name_result_and_detail_in_task_order():
    checks = [Check("map_audience", "later", True), Check("read_rfp", "first", False, "because")]
    rows = check_rows(checks)
    assert [r["Check"] for r in rows] == ["first", "later"]
    assert rows[0] == {"Result": "FAIL", "Graded by": "code", "Grades": "plain code",
                       "Task": TASKS[0].name, "Check": "first", "Detail": "because"}


def test_summary_counts_checks_and_tasks():
    assert summary([Check("read_rfp", "a", True), Check("read_rfp", "b", False)]) == (
        f"1 of 2 checks pass, covering 1 of {len(TASKS)} tasks.")


def test_expected_values_hide_the_working_note():
    c = case("chat_uncovered_trait")
    assert c.expected.get("draft") is True and "draft" not in expected_for_display(c)
    assert expected_for_display(c)["audience_uncovered_contains"] == ["pickleball"]


def test_a_check_is_graded_by_code_unless_it_is_labeled_judge():
    assert graded_by(Check("map_audience", "recall", True)) == "code"
    assert graded_by(Check("map_audience", "[judge] every trait is covered", True)) == "judge model"


def test_the_free_eval_has_no_judge_checks():
    assert {r["Graded by"] for r in check_rows(free_eval(case()))} == {"code"}


def test_a_task_graded_by_both_says_so():
    rows = {r.task_id: r for r in task_rows([Check("map_audience", "recall", True),
                                             Check("map_audience", "[judge] relevant", True)])}
    assert rows["map_audience"].graded_by == "code + judge model"
    assert rows["read_rfp"].graded_by == ""  # not checked, so nothing grades it


def test_tasks_say_whether_a_model_produces_what_they_grade():
    uses = {t.id: t.uses_model for t in TASKS}
    assert uses["extract_candidates"] and uses["map_audience"] and uses["identify_tiers"]
    assert not uses["compose_constraints"] and not uses["load_commitments"] and not uses["reconcile_candidates"]


def test_check_rows_say_what_each_check_grades():
    rows = {r["Check"]: r for r in check_rows(free_eval(case()))}
    assert rows["text was extracted from the PDF"]["Grades"] == "plain code"
    assert rows["advertiser matches expected"]["Grades"] == "model output"


# ---- in the app --------------------------------------------------------------


def evals_expander(at):
    found = [e for e in at.expander if e.label.startswith("Evals")]
    assert len(found) == 1
    return found[0]


def test_the_evals_are_on_every_main_screen_and_start_collapsed():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    evals_expander(at)  # Input
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    evals_expander(at)  # Verify
    at.radio(key="choice_goal_metric").set_value(at.radio(key="choice_goal_metric").options[0]).run()
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    evals_expander(at)  # Plan


def test_the_expander_shows_the_case_and_its_checks():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    exp = evals_expander(at)
    text = "\n".join(m.value for m in exp.markdown)
    assert "summit_ridge_clean" in text and "checks pass, covering" in text
    assert len(exp.tabs) == 3
    frames = [d.value for d in at.dataframe]
    assert any({"Task", "Phase", "Model involved", "Graded by"} <= set(f.columns) for f in frames)
    assert any("Check" in f.columns and "Result" in f.columns for f in frames)
    assert "FAIL" not in "".join(f.to_string() for f in frames)


def test_the_evals_follow_the_selected_case():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.selectbox(key="case_name").select("chat_uncovered_trait").run()
    assert not at.exception, at.exception
    text = "\n".join(m.value for m in evals_expander(at).markdown)
    assert "chat_uncovered_trait" in text
    shown = "".join(d.value.to_string() for d in at.dataframe)
    assert "reports the traits no segment covers" in shown
