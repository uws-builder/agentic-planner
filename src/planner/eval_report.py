"""What the UI shows about a case's evals: the same checks the eval grid runs, laid out to read.

The free run replays a case's saved model replies through run_case, so it costs nothing and
shows exactly what `scripts/run_evals.py` would show for that case. It proves the code around
the model; only `--live` measures the model itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from planner.cases import Case
from planner.audiences import AudienceMapping
from planner.checks import Check, checks_for, run_case, unrun_judge_checks
from planner.publishers import PublisherMapping
from planner.schema import Extraction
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
    pending: int = 0  # judge checks listed for this task but not run

    @property
    def result(self) -> str:
        if self.total == 0:
            return "judge not run" if self.pending else "not checked here"
        base = f"{'pass' if self.passed == self.total else 'FAIL'} {self.passed}/{self.total}"
        return f"{base} + {self.pending} judge not run" if self.pending else base


def free_eval(case: Case) -> list[Check] | None:
    """Run the case's checks against its saved replies. None when it has no saved replies. The judge
    checks that would run are listed but not run (ran=False): there is no judge here."""
    if not has_canned(case.name):
        return None
    return run_case(case, scripted_client(case.name), list_unrun_judge=True)


def live_eval(
    case: Case,
    extraction: Extraction,
    mapping: AudienceMapping | None,
    publisher_mapping: PublisherMapping | None,
) -> list[Check]:
    """The code checks on what a real model just produced for this case (free: no model call), with
    the judge checks listed but not run. Only meaningful when the run used the case's own inputs."""
    wanted = mapping if "audience_segments" in case.expected else None
    return checks_for(case, extraction, wanted, publisher_mapping) + unrun_judge_checks(extraction, wanted)


def with_judge_results(checks: list[Check], judged: list[Check]) -> list[Check]:
    """Swap the listed-but-not-run judge checks for the judge's real verdicts."""
    return [c for c in checks if c.ran] + judged


def task_rows(checks: list[Check]) -> list[TaskRow]:
    """One row per task, in the doc's order, whether or not this case checks it."""
    rows = []
    for t in TASKS:
        mine = [c for c in checks if c.task == t.id]
        ran = [c for c in mine if c.ran]
        graders = {graded_by(c) for c in mine}
        rows.append(TaskRow(t.id, t.name, t.phase, sum(c.passed for c in ran), len(ran), t.uses_model,
                            " + ".join(sorted(graders, key=lambda g: g != "code")), len(mine) - len(ran)))
    return rows


def check_rows(checks: list[Check]) -> list[dict[str, str]]:
    """One row per check, grouped by task in the doc's order."""
    names = {t.id: t.name for t in TASKS}
    uses_model = {t.id: t.uses_model for t in TASKS}
    order = {t.id: i for i, t in enumerate(TASKS)}
    return [
        {"Result": "not run" if not c.ran else "pass" if c.passed else "FAIL", "Graded by": graded_by(c),
         "Grades": "model output" if uses_model[c.task] else "plain code",
         "Task": names[c.task], "Check": c.name, "Detail": c.detail}
        for c in sorted(checks, key=lambda c: order[c.task])  # stable: checks stay in run order within a task
    ]


def summary(checks: list[Check]) -> str:
    ran = [c for c in checks if c.ran]
    covered = sum(1 for r in task_rows(checks) if r.total)
    text = f"{sum(c.passed for c in ran)} of {len(ran)} checks pass, covering {covered} of {len(TASKS)} tasks."
    if len(ran) < len(checks):
        text += f" {len(checks) - len(ran)} judge checks are listed but not run."
    return text


def expected_for_display(case: Case) -> dict[str, Any]:
    """The values the case is graded against, without the working notes."""
    return {k: v for k, v in case.expected.items() if k != "draft"}


def inputs_match_case(chat_text: str, pdf_path: str | None, case: Case) -> bool:
    """True when a run used the case's own chat and brief, so the case's right answers apply to it.
    An edited message or a different upload is a different request: its answers are not on file."""
    own_pdf = case.bundle.pdf.source if case.bundle.pdf is not None else None
    return chat_text.strip() == case.bundle.chat_text.strip() and pdf_path == own_pdf
