"""Judge-graded evals: the judge call, its strict validation, calibration against labeled
examples, and the judge checks in the grid.

A judge is a model and can be wrong, so what these prove is the machinery around it: it fails
closed, it is checked against human labels (a judge that always says pass, or always fail, is
caught), and a judge verdict is added beside the code-graded checks and never replaces them."""

from __future__ import annotations

import copy
import re

import pytest

from planner.cases import CASES_DIR, discover_judge_dirs, load_case, load_judge_case
from planner.checks import JUDGED_FIELDS, run_case
from planner.demo import scripted_client
from planner.judge import (
    FAITHFUL,
    MAPPING_CRITERIA,
    Calibration,
    Criterion,
    Row,
    TASKS,
    calibrate,
    criteria_for,
    format_calibration,
    judge,
    material_for,
    verdict_output,
)
from planner.model import ModelCallError, ScriptedClient
from planner.schema import SchemaError

C = [Criterion("a", "first thing"), Criterion("b", "second thing")]
JUDGE_CASES = [load_judge_case(d) for d in discover_judge_dirs()]


def verdicts(*pairs):
    return {"verdicts": [{"criterion": c, "passed": p, "reason": f"because {c}"} for c, p in pairs]}


def scripted(reply):
    return ScriptedClient([], by_output={"judge_verdicts": reply})


class Always:
    """A stand-in judge that answers every criterion it is asked, the same way."""

    def __init__(self, passed: bool, reason="because"):
        self.passed, self.reason, self.calls = passed, reason, []

    def call_json(self, system, user, spec):
        self.calls.append(user)
        ids = re.findall(r"^- (\S+?):", user.split("## Criteria")[1], flags=re.M)
        return {"verdicts": [{"criterion": i, "passed": self.passed, "reason": self.reason} for i in ids]}


# ---- the judge call ------------------------------------------------------------------


def test_verdicts_come_back_in_the_order_asked_with_reasons():
    out = judge("material", C, scripted(verdicts(("b", False), ("a", True))))
    assert [(v.criterion, v.passed) for v in out] == [("a", True), ("b", False)]
    assert out[1].reason == "because b"


def test_the_prompt_carries_the_material_each_criterion_and_a_strict_instruction():
    client = scripted(verdicts(("a", True), ("b", True)))
    judge("THE MATERIAL", C, client)
    call = client.calls[0]
    assert "THE MATERIAL" in call["user"] and "- a: first thing" in call["user"] and "- b: second thing" in call["user"]
    assert "strict" in call["system"].lower() and "fail" in call["system"].lower()
    assert call["output"] == "judge_verdicts"


def test_no_criteria_means_no_call():
    client = ScriptedClient([])
    assert judge("m", [], client) == [] and client.calls == []


@pytest.mark.parametrize("reply", [
    verdicts(("a", True)),                                   # skipped b: never a pass
    verdicts(("a", True), ("b", True), ("c", True)),         # graded something not asked
    verdicts(("a", True), ("a", False), ("b", True)),        # graded twice
    {"verdicts": [{"criterion": "a", "passed": "yes", "reason": "r"}, {"criterion": "b", "passed": True, "reason": "r"}]},
    {"verdicts": [{"criterion": "a", "passed": True}, {"criterion": "b", "passed": True, "reason": "r"}]},
    {"verdicts": "nope"},
    {},
])
def test_a_malformed_or_incomplete_reply_is_an_error_never_a_pass(reply):
    with pytest.raises(SchemaError):
        judge("m", C, scripted(reply))


def test_the_output_schema_is_closed():
    schema = verdict_output().json_schema
    assert schema["additionalProperties"] is False
    assert schema["properties"]["verdicts"]["items"]["additionalProperties"] is False


# ---- the labeled calibration cases ------------------------------------------------------


def test_the_calibration_cases_are_consistent():
    assert JUDGE_CASES
    for case in JUDGE_CASES:
        assert case.task in TASKS
        ids = {c.id for c in criteria_for(case.task)}
        assert case.labels and set(case.labels) <= ids, case.name
        assert material_for(case.task, case.material).strip()


@pytest.mark.parametrize("task", TASKS)
def test_every_task_has_good_examples_and_planted_bad_ones(task):
    labels = [v for c in JUDGE_CASES if c.task == task for v in c.labels.values()]
    assert True in labels and False in labels


def test_every_case_with_a_bad_label_says_what_is_wrong_with_it():
    for case in JUDGE_CASES:
        if not all(case.labels.values()):
            raw = (CASES_DIR.parent / "judge_cases" / case.name / "case.json").read_text()
            assert '"why"' in raw, case.name


# ---- calibration: catching bad judges ------------------------------------------------------


class Oracle:
    """Answers each case from its own labels, in order: a judge that agrees with every human label."""

    def __init__(self, cases, flip=()):
        self.queue = []
        for case in cases:
            ids = [c.id for c in criteria_for(case.task)]
            self.queue.append({"verdicts": [
                {"criterion": i, "passed": (not case.labels[i]) if (case.name, i) in flip else case.labels.get(i, True),
                 "reason": "r"} for i in ids]})

    def call_json(self, system, user, spec):
        return self.queue.pop(0)


def test_a_judge_that_agrees_with_every_label_is_trustworthy():
    cal = calibrate(JUDGE_CASES, Oracle(JUDGE_CASES))
    assert cal.agreement == 1.0 and cal.false_passes == 0 and cal.trustworthy()


def test_a_lenient_judge_that_passes_everything_is_not_trusted():
    cal = calibrate(JUDGE_CASES, Always(True))
    assert cal.false_passes > 0 and not cal.trustworthy()


def test_a_harsh_judge_that_fails_everything_is_not_trusted():
    cal = calibrate(JUDGE_CASES, Always(False))
    assert cal.false_passes == 0 and cal.false_fails > 0 and cal.agreement < 0.9 and not cal.trustworthy()


def test_one_false_pass_is_enough_to_lose_trust_even_at_high_agreement():
    bad = next(c for c in JUDGE_CASES if not all(c.labels.values()))
    criterion = next(k for k, v in bad.labels.items() if not v)
    cal = calibrate(JUDGE_CASES, Oracle(JUDGE_CASES, flip={(bad.name, criterion)}))
    assert cal.agreement > 0.9 and cal.false_passes == 1 and not cal.trustworthy()


def test_a_case_the_judge_cannot_grade_counts_against_trusting_it():
    class Broken(Oracle):
        def call_json(self, system, user, spec):
            if len(self.queue) == len(JUDGE_CASES) - 1:
                raise ModelCallError("down")
            return super().call_json(system, user, spec)

    cal = calibrate(JUDGE_CASES, Broken(JUDGE_CASES))
    assert cal.errors and not cal.trustworthy()


def test_only_labeled_criteria_are_scored():
    case = next(c for c in JUDGE_CASES if c.name == "map_irrelevant_extras")
    assert set(case.labels) < {c.id for c in MAPPING_CRITERIA}
    cal = calibrate([case], Always(True))
    assert {r.criterion for r in cal.rows} == set(case.labels)


def test_consistency_across_repeats_is_measured():
    case = next(c for c in JUDGE_CASES if c.name == "faith_good")

    class Flaky:
        n = 0

        def call_json(self, system, user, spec):
            self.n += 1
            return {"verdicts": [{"criterion": "supported", "passed": self.n % 2 == 0, "reason": "r"}]}

    cal = calibrate([case], Flaky(), repeat=4)
    assert cal.rows[0].verdicts == (False, True, False, True) and cal.stability == 0.0


def test_the_report_names_false_passes_and_gives_a_verdict():
    text = format_calibration(calibrate(JUDGE_CASES, Always(True)))
    assert "FALSE PASS" in text and "NOT TRUSTED" in text
    assert "TRUSTWORTHY" in format_calibration(calibrate(JUDGE_CASES, Oracle(JUDGE_CASES)))


def test_row_arithmetic():
    row = Row("c", "x", label=False, verdicts=(True, False, True))
    assert (row.false_passes, row.false_fails, row.agreed, row.stable) == (2, 0, 1, False)


# ---- judge checks in the grid ------------------------------------------------------------------


def full_run(case_name="summit_ridge_clean", judge_client=None):
    case = load_case(CASES_DIR / case_name)
    return run_case(case, scripted_client(case_name), judge_client=judge_client)


def test_without_a_judge_there_are_no_judge_checks():
    assert not [c for c in full_run() if c.name.startswith("[judge]")]


def test_a_passing_judge_adds_labeled_checks_to_the_right_tasks():
    judge_checks = [c for c in full_run(judge_client=Always(True)) if c.name.startswith("[judge]")]
    assert judge_checks and all(c.passed for c in judge_checks)
    by_task = {c.task for c in judge_checks}
    assert {"resolve_goal", "resolve_audience", "map_audience", "extract_candidates"} <= by_task
    assert {c.name for c in judge_checks if c.task == "map_audience"} == {
        "[judge] every chosen segment is called for by the description",
        "[judge] every trait is covered, or the rationale says it is not",
        "[judge] the rationales are accurate"}


def test_a_failing_judge_verdict_fails_its_check_with_the_reason():
    bad = [c for c in full_run(judge_client=Always(False, "income is not in the quote")) if c.name.startswith("[judge]")]
    assert bad and not any(c.passed for c in bad)
    assert any("income is not in the quote" in c.detail for c in bad)


def test_judge_checks_are_added_beside_the_code_checks_never_instead():
    plain = [c for c in full_run() if not c.name.startswith("[judge]")]
    judged = [c for c in full_run(judge_client=Always(True)) if not c.name.startswith("[judge]")]
    assert [(c.task, c.name, c.passed) for c in plain] == [(c.task, c.name, c.passed) for c in judged]


def test_a_judge_that_passes_cannot_rescue_a_failing_code_check():
    case = load_case(CASES_DIR / "summit_ridge_clean")
    client = scripted_client(case.name)
    client.responses[0] = copy.deepcopy(client.responses[0])
    for c in client.responses[0]["budget_usd"]:
        c["value"] = 750000  # the code-graded budget check will fail
    checks = run_case(case, client, judge_client=Always(True))
    assert any(not c.passed and c.task == "resolve_budget" for c in checks)


class Skipper:
    def call_json(self, system, user, spec):
        return {"verdicts": []}  # answers nothing


class Down:
    def call_json(self, system, user, spec):
        raise ModelCallError("judge is down")


@pytest.mark.parametrize("broken,needle", [(Skipper(), "SchemaError"), (Down(), "ModelCallError")])
def test_a_judge_that_cannot_grade_fails_closed_never_passes(broken, needle):
    judged = [c for c in full_run(judge_client=broken) if c.name.startswith("[judge]")]
    assert judged and not any(c.passed for c in judged)
    assert all("could not be graded" in c.detail and needle in c.detail for c in judged)


def test_every_judged_field_is_a_free_text_field_code_cannot_grade():
    assert set(JUDGED_FIELDS) == {"goal_metric", "target_audience", "buying_preferences", "audience_provider_restriction"}


def test_the_faithfulness_criterion_tells_the_judge_what_does_and_does_not_count():
    assert "added specific" in FAITHFUL.text.lower() and "rewording" in FAITHFUL.text.lower()
