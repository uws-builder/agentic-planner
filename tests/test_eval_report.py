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
    assert free_eval(c) == run_case(c, scripted_client(c.name), list_unrun_judge=True)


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


def test_the_free_eval_lists_judge_checks_but_runs_none_of_them():
    checks = free_eval(case())
    judge = [c for c in checks if graded_by(c) == "judge model"]
    assert judge and all(not c.ran for c in judge)
    assert all(c.ran for c in checks if graded_by(c) == "code")
    assert {r["Result"] for r in check_rows(checks) if r["Graded by"] == "judge model"} == {"not run"}


def test_unrun_judge_checks_do_not_count_as_failures_or_passes():
    checks = free_eval(case())
    assert not failures({"x": checks})
    row = {r.task_id: r for r in task_rows(checks)}["map_audience"]
    assert row.pending == 3 and row.total == 3 and row.result == "pass 3/3 + 3 judge not run"
    assert "judge checks are listed but not run" in summary(checks)


def test_the_listed_judge_checks_are_exactly_the_ones_a_judge_would_run():
    import re

    class Always:  # a judge that passes every criterion
        def call_json(self, system, user, spec):
            ids = re.findall(r"^- (\S+?):", user.split("## Criteria")[1], flags=re.M)
            return {"verdicts": [{"criterion": i, "passed": True, "reason": "ok"} for i in ids]}

    for name in ("summit_ridge_clean", "chat_uncovered_trait", "chat_only_complete", "chat_two_goals"):
        c = case(name)
        listed = {(k.task, k.name) for k in free_eval(c) if not k.ran}
        ran = {(k.task, k.name) for k in run_case(c, scripted_client(name), judge_client=Always())
               if graded_by(k) == "judge model"}
        assert listed == ran and listed, name


def test_a_live_output_is_graded_by_the_same_code_checks_and_lists_the_judge_ones():
    from planner.audiences import map_audience
    from planner.checks import constraints_for_case
    from planner.eval_report import live_eval, with_judge_results
    from planner.publishers import map_publishers
    from planner.services import FakeAudienceCatalog, FakePublisherCatalog
    from planner.summarize import extract_intent, reconcile

    c = case("chat_uncovered_trait")
    client = scripted_client(c.name)
    ext = extract_intent(c.bundle, client)
    rec = reconcile(ext)
    mapping = map_audience(rec["target_audience"].value or [], FakeAudienceCatalog().segments(),
                           constraints_for_case(c, rec).allowed_providers, client)
    pm = map_publishers(rec["restricted_publishers"].value or [], FakePublisherCatalog().publishers(), client)
    checks = live_eval(c, ext, mapping, pm)
    assert not failures({"x": checks})
    assert any(not k.ran for k in checks) and any(k.ran for k in checks)
    verdict = Check("map_audience", "[judge] the rationales are accurate", False, "it lied")
    merged = with_judge_results(checks, [verdict])
    assert all(k.ran for k in merged) and verdict in merged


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


# ---- judge checks and real-model mode ---------------------------------------


def test_inputs_match_the_case_only_when_message_and_brief_are_its_own():
    from planner.eval_report import inputs_match_case

    c = case()
    own_pdf = c.bundle.pdf.source
    assert inputs_match_case(c.bundle.chat_text, own_pdf, c)
    assert inputs_match_case("  " + c.bundle.chat_text + "\n", own_pdf, c)
    assert not inputs_match_case(c.bundle.chat_text + " Also $5M.", own_pdf, c)
    assert not inputs_match_case(c.bundle.chat_text, "/tmp/other.pdf", c)
    assert not inputs_match_case(c.bundle.chat_text, None, c)


def test_demo_mode_lists_the_judge_checks_as_not_run():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    frames = "".join(d.value.to_string() for d in at.dataframe)
    assert "[judge]" in frames and "not run" in frames


@pytest.fixture
def real_mode(monkeypatch):
    """Real-model mode with the model replaced by saved replies and a judge that passes everything."""
    import re

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    monkeypatch.delenv("PLANNER_DEMO_ONLY", raising=False)
    monkeypatch.setattr("planner.model.AnthropicClient", lambda *a, **k: scripted_client("summit_ridge_clean"))
    calls = []

    class Always:
        def call_json(self, system, user, spec):
            calls.append(user)
            ids = re.findall(r"^- (\S+?):", user.split("## Criteria")[1], flags=re.M)
            return {"verdicts": [{"criterion": i, "passed": True, "reason": "ok"} for i in ids]}

    monkeypatch.setattr("planner.judge.make_judge_client", lambda: Always())
    return calls


def build_in_real_mode(chat_text: str | None = None) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.radio(key="mode").set_value("Real model").run()
    assert not at.exception, at.exception
    at.selectbox(key="case_name").select("summit_ridge_clean").run()
    if chat_text is not None:
        at.text_area(key="chat_text").set_value(chat_text).run()
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    return at


def test_in_real_mode_the_judge_grades_the_real_output_with_no_button(real_mode):
    at = build_in_real_mode()
    assert "run_judge" not in {b.key for b in at.button if b.key}
    frames = "".join(d.value.to_string() for d in at.dataframe)
    assert "[judge]" in frames and "not run" not in frames and "FAIL" not in frames
    assert real_mode  # the judge was actually asked


def test_a_judge_that_cannot_start_is_a_note_not_a_failed_run(real_mode, monkeypatch):
    def broken():
        raise RuntimeError("no judge key")

    monkeypatch.setattr("planner.judge.make_judge_client", broken)
    at = build_in_real_mode()
    assert not at.exception, at.exception
    assert any("The judge could not run" in w.value and "no judge key" in w.value for w in at.warning)
    assert "not run" in "".join(d.value.to_string() for d in at.dataframe)


def test_an_edited_request_is_not_judged_or_graded_against_the_cases_answers(real_mode):
    at = build_in_real_mode("A different request entirely, $5,000,000.")
    assert real_mode == []  # no judge calls: the case's answers don't apply to this request
