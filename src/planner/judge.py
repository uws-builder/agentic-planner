"""LLM-as-judge grading, for what code cannot grade, with the judge itself checked.

Code-graded checks stay primary: exact values, invariants, verbatim quotes. A judge is only
used where the question is a judgment: is this audience mapping *relevant*, is this extracted
text *supported by its quote*. A judge is a model, so it can be wrong, so:

  - it grades against an explicit rubric, one criterion at a time, strictly (in doubt: fail);
  - it fails closed: a reply that skips or invents a criterion is an error, never a pass;
  - it is CALIBRATED before it is trusted: judge_cases/ holds labeled good and planted-bad
    examples, and `calibrate` measures agreement, false passes (the dangerous kind: a bad
    output the judge let through) and consistency across repeated runs.

A different model than the one being graded is better (a model tends to like its own work);
set PLANNER_JUDGE_MODEL to choose one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from planner.model import ModelClient, OutputSpec
from planner.schema import SchemaError

OUTPUT_NAME = "judge_verdicts"

SYSTEM_PROMPT = """\
You are a strict grader. You are given some material and a list of criteria. For EACH criterion \
decide pass or fail, and give a one-sentence reason that points at the specific thing you saw.

Rules:
- Grade only against the criterion's own words. Do not add standards of your own.
- Be strict: if you are unsure, or the evidence is thin, the answer is fail.
- Judge what is actually in the material, not what the author probably meant.
- Answer every criterion exactly once, using its id exactly as given.
"""


@dataclass(frozen=True)
class Criterion:
    id: str
    text: str


@dataclass(frozen=True)
class Verdict:
    criterion: str
    passed: bool
    reason: str


def verdict_output() -> OutputSpec:
    return OutputSpec(
        OUTPUT_NAME,
        "A pass or fail verdict, with a reason, for each criterion.",
        {
            "type": "object",
            "properties": {
                "verdicts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "criterion": {"type": "string"},
                            "passed": {"type": "boolean"},
                            "reason": {"type": "string"},
                        },
                        "required": ["criterion", "passed", "reason"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["verdicts"],
            "additionalProperties": False,
        },
    )


def judge(material: str, criteria: list[Criterion], client: ModelClient) -> list[Verdict]:
    """Grade `material` against `criteria`. Raises SchemaError unless every criterion is
    answered exactly once (fail closed: a skipped criterion is never a pass)."""
    if not criteria:
        return []
    listing = "\n".join(f"- {c.id}: {c.text}" for c in criteria)
    raw = client.call_json(SYSTEM_PROMPT, f"## Material\n{material}\n\n## Criteria\n{listing}", verdict_output())
    items = raw.get("verdicts") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise SchemaError("judge reply must have a 'verdicts' list")
    wanted = {c.id for c in criteria}
    seen: dict[str, Verdict] = {}
    for item in items:
        ok = (
            isinstance(item, dict)
            and isinstance(item.get("criterion"), str)
            and isinstance(item.get("passed"), bool)
            and isinstance(item.get("reason"), str)
        )
        if not ok:
            raise SchemaError(f"bad judge verdict: {item!r}")
        if item["criterion"] not in wanted:
            raise SchemaError(f"judge graded a criterion that was not asked: {item['criterion']!r}")
        if item["criterion"] in seen:
            raise SchemaError(f"judge graded {item['criterion']!r} twice")
        seen[item["criterion"]] = Verdict(item["criterion"], item["passed"], item["reason"].strip())
    missing = sorted(wanted - set(seen))
    if missing:
        raise SchemaError(f"judge skipped: {', '.join(missing)}")
    return [seen[c.id] for c in criteria]  # in the order asked


def make_judge_client() -> ModelClient:
    """The judge's model: PLANNER_JUDGE_MODEL if set, else the usual default."""
    from planner.model import AnthropicClient

    return AnthropicClient(model=os.environ.get("PLANNER_JUDGE_MODEL") or None)


# ---- what we ask the judge ---------------------------------------------------------------

MAPPING_CRITERIA = (
    Criterion("relevant", "Every chosen segment is clearly called for by the audience descriptions. "
              "A segment for a trait nobody mentioned (or a loose, stretched match) fails."),
    Criterion("covered", "Every trait in the audience descriptions (age, interest, behavior, income, ...) is "
              "covered by a chosen segment, or is listed under the traits the mapper says nothing covers (or a "
              "rationale says plainly that it is not covered). A trait that is silently dropped fails, and so "
              "does a trait listed as uncovered when a chosen segment plainly covers it."),
    Criterion("rationale_true", "Each rationale states only things that are true of the chosen segments and the "
              "description. A rationale that claims coverage the segments do not provide fails."),
)

FAITHFUL = Criterion("supported", "Everything the value asserts is stated, or directly implied, by the quote. "
                     "Any added specific (a number, an income level, a share of budget, a trait) or a changed "
                     "meaning fails. Mere rewording, shortening and normalizing do not.")


def mapping_material(descriptions: list[str], selections: list[dict[str, str]],
                     uncovered: list[dict[str, str]] | None = None) -> str:
    lines = ["Audience descriptions:"] + [f"{i}. {d}" for i, d in enumerate(descriptions, 1)]
    lines += ["", "Chosen segments (each with the rationale given for it):"]
    for s in selections:
        lines.append(f"- {s['segment']}  | for: {s['description']}  | rationale: {s['rationale']}")
    if not selections:
        lines.append("- (none)")
    lines += ["", "Traits the mapper says no chosen segment covers:"]
    lines += [f"- {u['trait']}  | from: {u['description']}" for u in (uncovered or [])] or ["- (none listed)"]
    return "\n".join(lines)


def faithfulness_material(field: str, source: str, value: str, quote: str) -> str:
    return (f"Field: {field}\nSource: {source}\nValue (what was extracted): {value}\n"
            f"Quote (what the source actually says): {quote}")


# ---- calibration: is the judge itself any good? -----------------------------------------------

TASKS = ("mapping_relevance", "extraction_faithfulness")


def criteria_for(task: str) -> list[Criterion]:
    if task == "mapping_relevance":
        return list(MAPPING_CRITERIA)
    if task == "extraction_faithfulness":
        return [FAITHFUL]
    raise ValueError(f"unknown judge task {task!r}")


def material_for(task: str, material: dict[str, Any]) -> str:
    if task == "mapping_relevance":
        return mapping_material(material["descriptions"], material["selections"], material.get("uncovered"))
    return faithfulness_material(material["field"], material["source"], material["value"], material["quote"])


@dataclass(frozen=True)
class Row:
    case: str
    criterion: str
    label: bool  # what a person decided is right
    verdicts: tuple[bool, ...]  # what the judge said, one per repeat

    @property
    def false_passes(self) -> int:
        return sum(1 for v in self.verdicts if v and not self.label)

    @property
    def false_fails(self) -> int:
        return sum(1 for v in self.verdicts if not v and self.label)

    @property
    def agreed(self) -> int:
        return sum(1 for v in self.verdicts if v == self.label)

    @property
    def stable(self) -> bool:
        return len(set(self.verdicts)) == 1


@dataclass(frozen=True)
class Calibration:
    rows: tuple[Row, ...]
    errors: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        return sum(len(r.verdicts) for r in self.rows)

    @property
    def agreement(self) -> float:
        return sum(r.agreed for r in self.rows) / self.total if self.total else 0.0

    @property
    def false_passes(self) -> int:
        return sum(r.false_passes for r in self.rows)

    @property
    def false_fails(self) -> int:
        return sum(r.false_fails for r in self.rows)

    @property
    def stability(self) -> float:
        return sum(r.stable for r in self.rows) / len(self.rows) if self.rows else 0.0

    def trustworthy(self, min_agreement: float = 0.9) -> bool:
        """A judge is only trusted when it never let a labeled-bad output through, agrees with the
        labels often enough, and every case could be graded."""
        return not self.errors and self.false_passes == 0 and self.agreement >= min_agreement


def calibrate(cases: list[Any], client: ModelClient, repeat: int = 1) -> Calibration:
    """Run the judge over labeled cases and compare with the labels. A case the judge could not
    grade (malformed reply, a call error) is an error and counts against trusting it."""
    rows: list[Row] = []
    errors: list[str] = []
    for case in cases:
        criteria = criteria_for(case.task)
        material = material_for(case.task, case.material)
        results: dict[str, list[bool]] = {c.id: [] for c in criteria}
        try:
            for _ in range(repeat):
                for v in judge(material, criteria, client):
                    results[v.criterion].append(v.passed)
        except Exception as err:  # noqa: BLE001 - an ungradable case is a finding, not a crash
            errors.append(f"{case.name}: {type(err).__name__}: {err}")
            continue
        for c in criteria:
            if c.id in case.labels:  # only criteria a person labeled with confidence are scored
                rows.append(Row(case.name, c.id, case.labels[c.id], tuple(results[c.id])))
    return Calibration(tuple(rows), tuple(errors))


def format_calibration(cal: Calibration) -> str:
    lines = [f"{'case':34} {'criterion':15} {'label':6} judge"]
    for r in cal.rows:
        said = "".join("P" if v else "F" for v in r.verdicts)
        flag = "  FALSE PASS" if r.false_passes else ("  false fail" if r.false_fails else "")
        lines.append(f"{r.case:34} {r.criterion:15} {'pass' if r.label else 'fail':6} {said}{flag}")
    lines += ["", f"agreement with labels: {cal.agreement:.0%} of {cal.total} verdicts",
              f"false passes (bad output let through): {cal.false_passes}",
              f"false fails (good output rejected): {cal.false_fails}",
              f"consistent across repeats: {cal.stability:.0%} of criteria"]
    for e in cal.errors:
        lines.append(f"could not grade: {e}")
    lines.append("verdict: " + ("TRUSTWORTHY" if cal.trustworthy() else "NOT TRUSTED yet"))
    return "\n".join(lines)
