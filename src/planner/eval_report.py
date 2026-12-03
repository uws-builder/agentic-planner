"""What the UI shows about a case's evals: the same checks the eval grid runs, laid out to read.

The free run replays a case's saved model replies through run_case, so it costs nothing and
shows exactly what `scripts/run_evals.py` would show for that case. It proves the code around
the model; only `--live` measures the model itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from planner.cases import Case
from planner.checks import Check, run_case
from planner.demo import has_canned, scripted_client
from planner.tasks import TASKS


JUDGE_PREFIX = "[judge]"


def graded_by(check: Check) -> str:
    """Who decides pass or fail: plain code, or a judge model (its checks are labeled [judge])."""
    return "judge model" if check.name.startswith(JUDGE_PREFIX) else "code"


@dataclass(frozen=True)
class TaskRow:
    task_id: str
    name: str
    phase: str
    passed: int
    total: int  # 0 means this case has no check for the task
    uses_model: bool = False  # a model produces the output this task's checks grade
    graded_by: str = ""  # "code", "judge model" or "code + judge model"; empty when not checked

    @property
    def result(self) -> str:
        if self.total == 0:
            return "not checked here"
        return f"{'pass' if self.passed == self.total else 'FAIL'} {self.passed}/{self.total}"


def free_eval(case: Case) -> list[Check] | None:
    """Run the case's checks against its saved replies. None when it has no saved replies."""
    if not has_canned(case.name):
        return None
    return run_case(case, scripted_client(case.name))


def task_rows(checks: list[Check]) -> list[TaskRow]:
    """One row per task, in the doc's order, whether or not this case checks it."""
    rows = []
    for t in TASKS:
        mine = [c for c in checks if c.task == t.id]
        graders = {graded_by(c) for c in mine}
        rows.append(TaskRow(t.id, t.name, t.phase, sum(c.passed for c in mine), len(mine), t.uses_model,
                            " + ".join(sorted(graders, key=lambda g: g != "code"))))
    return rows


def check_rows(checks: list[Check]) -> list[dict[str, str]]:
    """One row per check, grouped by task in the doc's order."""
    names = {t.id: t.name for t in TASKS}
    uses_model = {t.id: t.uses_model for t in TASKS}
    order = {t.id: i for i, t in enumerate(TASKS)}
    return [
        {"Result": "pass" if c.passed else "FAIL", "Graded by": graded_by(c),
         "Grades": "model output" if uses_model[c.task] else "plain code",
         "Task": names[c.task], "Check": c.name, "Detail": c.detail}
        for c in sorted(checks, key=lambda c: order[c.task])  # stable: checks stay in run order within a task
    ]


def summary(checks: list[Check]) -> str:
    covered = sum(1 for r in task_rows(checks) if r.total)
    passed = sum(c.passed for c in checks)
    return f"{passed} of {len(checks)} checks pass, covering {covered} of {len(TASKS)} tasks."


def expected_for_display(case: Case) -> dict[str, Any]:
    """The values the case is graded against, without the working notes."""
    return {k: v for k, v in case.expected.items() if k != "draft"}
