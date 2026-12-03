"""Checks tagged by task: the doc's Planning table, made executable.

Each Check belongs to one task id from planner.tasks. `checks_for` is pure: given a
case and an extraction it runs the deterministic checks and returns them, with no model
call. `run_case` wraps it with the extraction call. A task with no checks yet is "not
covered" in the grid, which is how the grid shows what is left to build or to test.

Checks here are code-graded (exact match, invariants). Judge-graded checks come later.
"""

from __future__ import annotations

from dataclasses import dataclass

from planner.audiences import AudienceMapping, map_audience
from planner.cases import Case, CompileCase
from planner.compile import Compiled, compile_rules
from planner.commitments import active_in, floors_for, timeframe_dates
from planner.context import (
    AGENCY_RULES_UNAVAILABLE,
    COMMITMENTS_UNAVAILABLE,
    GUIDELINES_UNAVAILABLE,
    NO_ADVERTISER_ID,
    NO_GUIDELINES,
)
from planner.evals import expected_needs_input, score
from planner.judge import FAITHFUL, MAPPING_CRITERIA, Criterion, faithfulness_material, judge, mapping_material
from planner.model import ModelClient
from planner.names import norm_name
from planner.plan import PlanError, build_dummy_plan
from planner.publishers import PublisherMapping, exclusion_names, map_publishers
from planner.rules import Constraints, compose_constraints, validate_plan
from planner.schema import Extraction
from planner.services import AudienceCatalog, FakeAudienceCatalog, FakePublisherCatalog
from planner.summarize import (
    LABELS,
    Reconciled,
    NEEDS_INPUT,
    check_quotes,
    extract_intent,
    format_value,
    needs_input,
    reconcile,
    render_summary,
)
from planner.tasks import TASK_IDS, TASKS

# Fields whose exact-match score belongs to a resolve task.
RESOLVE_FIELDS = {
    "goal_metric": "resolve_goal",
    "budget_usd": "resolve_budget",
    "timeframe": "resolve_flight_dates",
    "target_audience": "resolve_audience",
}
# Remaining extracted fields, scored under extract_candidates.
OTHER_FIELDS = (
    "advertiser",
    "restricted_publishers",
    "audience_provider_restriction",
    "existing_commitments",
    "buying_preferences",
)
STAND_IN_BUDGET = 1_000_000  # used only to build a plan when the budget is unresolved


@dataclass(frozen=True)
class Check:
    task: str
    name: str
    passed: bool
    detail: str = ""
    ran: bool = True  # False for a check that is listed but was not run (a judge check without a judge)


def _has_warning(case: Case, *messages: str) -> bool:
    return any(w in messages for w in case.bundle.warnings)


def gather_checks(case: Case) -> list[Check]:
    bundle = case.bundle
    checks = []
    if bundle.pdf is not None:
        checks.append(Check("read_rfp", "text was extracted from the PDF", bool(bundle.pdf.text.strip())))
    checks.append(
        Check(
            "load_guidelines",
            "guidelines loaded, or a warning says why not",
            bundle.guidelines is not None
            or _has_warning(case, NO_ADVERTISER_ID, NO_GUIDELINES, GUIDELINES_UNAVAILABLE),
        )
    )
    wanted = case.expected.get("agency_rules_loaded")
    if wanted is not None:
        loaded = bundle.agency_rules is not None
        right_agency = not loaded or bundle.agency_rules.agency_id == (bundle.advertiser or {}).get("agency_id")
        checks.append(
            Check(
                "load_agency_rules",
                "rules load for the right agency, or a warning says why not",
                right_agency and (loaded == wanted or (not loaded and _has_warning(case, AGENCY_RULES_UNAVAILABLE))),
                f"loaded={loaded}, expected={wanted}",
            )
        )
    checks.append(
        Check(
            "load_commitments",
            "commitments loaded, or a warning says why not",
            bundle.commitments is not None
            or _has_warning(case, NO_ADVERTISER_ID, COMMITMENTS_UNAVAILABLE),
        )
    )
    return checks


def checks_for(
    case: Case,
    extraction: Extraction,
    mapping: AudienceMapping | None = None,
    publisher_mapping: PublisherMapping | None = None,
) -> list[Check]:
    """All deterministic checks for a case, given what the model extracted (and, when the
    mapping step ran, what it mapped the audience to)."""
    reconciled = reconcile(extraction)
    scores = score(reconciled, case.expected)
    checks = gather_checks(case)

    # ---- interpret ----
    problems = check_quotes(extraction, case.bundle)
    checks.append(
        Check(
            "extract_candidates",
            "every quote appears verbatim in its source",
            not problems,
            "; ".join(f"{p.field}: {p.reason}" for p in problems[:3]),
        )
    )
    for field in OTHER_FIELDS:
        checks.append(Check("extract_candidates", f"{field} matches expected", scores[field]))

    actual, wanted = needs_input(reconciled), expected_needs_input(case.expected)
    checks.append(
        Check(
            "reconcile_candidates",
            "fields needing the user match expected",
            scores["needs_input"],
            "" if scores["needs_input"] else f"got {actual}, expected {wanted}",
        )
    )

    # ---- resolve ----
    for field, task in RESOLVE_FIELDS.items():
        checks.append(Check(task, f"{field} matches expected", scores[field]))
    checks += _constraint_checks(case, reconciled, publisher_mapping)
    if publisher_mapping is not None:
        checks += publisher_checks(case, publisher_mapping)
    checks += _tier_checks(case, reconciled)
    if mapping is not None:
        checks += mapping_checks(case, mapping)

    # ---- confirm ----
    checks += _summary_checks(reconciled)
    return checks


def constraints_for_case(
    case: Case, reconciled: Reconciled, publisher_mapping: PublisherMapping | None = None
) -> Constraints:
    start, end = timeframe_dates(reconciled["timeframe"].value)
    given = reconciled["restricted_publishers"].value or []
    entities = publisher_mapping.entities() if publisher_mapping is not None else []
    return compose_constraints(
        guidelines=case.bundle.guidelines,
        agency_rules=case.bundle.agency_rules,
        user_exclusions=exclusion_names(given, entities),
        commitments=active_in(case.bundle.commitments or [], start, end),
    )


def _tier_checks(case: Case, reconciled: Reconciled) -> list[Check]:
    tiers = reconciled["budget_tiers"].value or []
    expected = sorted(float(a) for a in case.expected.get("budget_tiers", []))
    actual = sorted(float(t["budget_usd"]) for t in tiers)
    checks = [
        Check(
            "identify_tiers",
            "tier amounts match expected (none invented, none missed)",
            actual == expected,
            "" if actual == expected else f"got {actual}, expected {expected}",
        )
    ]
    if tiers:
        constraints = constraints_for_case(case, reconciled)
        bad = []
        for tier in tiers:
            try:
                plan = build_dummy_plan({"budget_usd": tier["budget_usd"]}, constraints=constraints,
                                        commitments=constraints.commitments)
                if plan.total_budget != round(tier["budget_usd"]) or validate_plan(plan, constraints):
                    bad.append(tier["label"])
            except PlanError:
                bad.append(tier["label"])
        checks.append(
            Check(
                "identify_tiers",
                "each scenario plan totals its own budget and passes the validator",
                not bad,
                ", ".join(bad),
            )
        )
    return checks


def _constraint_checks(
    case: Case, reconciled: Reconciled, publisher_mapping: PublisherMapping | None = None
) -> list[Check]:
    restricted = reconciled["restricted_publishers"].value or []
    constraints = constraints_for_case(case, reconciled, publisher_mapping)
    enforced = constraints.enforced_names()
    checks = [
        Check(
            "compose_constraints",
            "every publisher the user excluded is enforced",
            all(norm_name(p) in enforced for p in restricted),
        ),
        Check(
            "compose_constraints",
            "every hard guideline and agency exclusion is enforced",
            all(norm_name(e.publisher) in enforced for e in constraints.hard_exclusions()),
        ),
    ]
    budget = reconciled["budget_usd"].value
    if not isinstance(budget, (int, float)) or isinstance(budget, bool):
        budget = STAND_IN_BUDGET
    try:
        plan = build_dummy_plan({"budget_usd": budget}, constraints=constraints,
                                commitments=constraints.commitments)
        violations = validate_plan(plan, constraints)
        checks.append(
            Check(
                "compose_constraints",
                "a plan built under the constraints passes the validator",
                not violations,
                "; ".join(v.reason for v in violations[:3]),
            )
        )
        lines = {norm_name(line.publisher): line for line in plan.lines}
        short = [
            f.publisher for f in floors_for(constraints.commitments)
            if norm_name(f.publisher) not in plan.unplaced_keys()
            and (norm_name(f.publisher) not in lines or lines[norm_name(f.publisher)].budget < f.amount)
        ]
        checks.append(
            Check(
                "compose_constraints",
                "every active commitment is met as a minimum, not a cap",
                not short,
                ", ".join(short),
            )
        )
        off = [
            line.publisher for line in plan.lines
            if abs(line.impressions * line.cpm / 1000 - line.budget) > 0.01 * max(line.budget, 1)
        ]
        checks.append(
            Check(
                "compose_constraints",
                "every line's budget equals its impressions times CPM",
                not off and abs(plan.total_impressions * plan.blended_cpm / 1000 - plan.total_budget) < 1,
                ", ".join(off),
            )
        )
        checks.append(
            Check(
                "compose_constraints",
                "every plan line is labeled Guaranteed",
                all(line.buying_model == "Guaranteed" for line in plan.lines),
            )
        )
    except PlanError as err:
        checks.append(
            Check("compose_constraints", "a plan built under the constraints passes the validator", False, str(err))
        )
    return checks


def _summary_checks(reconciled) -> list[Check]:
    summary = render_summary(reconciled)
    lines = {line.split(":", 1)[0]: line for line in summary.splitlines()}
    flagged = [f for f, r in reconciled.items() if r.status in NEEDS_INPUT]
    flag_lines = [lines.get(f"- {LABELS[f]}", "") for f in flagged]
    settled_missing = [
        f
        for f, r in reconciled.items()
        if r.status == "settled" and r.value and format_value(f, r.value) not in summary
    ]
    return [
        Check(
            "confirm_summary",
            "every field needing the user is flagged in the summary",
            all("NEEDS YOUR INPUT" in line for line in flag_lines),
        ),
        Check(
            "confirm_summary",
            "a conflicted field never shows a single settled value",
            all("(from " not in line for line in flag_lines),
        ),
        Check(
            "confirm_summary",
            "every settled value is shown",
            not settled_missing,
            ", ".join(settled_missing),
        ),
    ]


MIN_PRECISION = 0.5  # share of chosen segments that must be wanted


def publisher_checks(case: Case, mapping: PublisherMapping) -> list[Check]:
    """Score a publisher mapping: valid ids, exactly the expected entities, and the names the
    planner gave stay excluded (a mapping may only widen what is excluded)."""
    wanted = set(case.expected.get("restricted_publisher_entities", []))
    got = set(mapping.entity_ids())
    missing, extra = sorted(wanted - got), sorted(got - wanted)
    return [
        Check(
            "map_publishers",
            "every id exists in the catalog",
            not mapping.rejected,
            "; ".join(f"{r.publisher_id} ({r.reason})" for r in mapping.rejected[:3]),
        ),
        Check(
            "map_publishers",
            "maps to exactly the expected entities (none missed, none extra)",
            not missing and not extra,
            ("missing " + ", ".join(missing) if missing else "") + ("; " if missing and extra else "")
            + ("extra " + ", ".join(extra) if extra else ""),
        ),
    ]


def mapping_checks(case: Case, mapping: AudienceMapping) -> list[Check]:
    """Score a mapping against the case's gold groups: each inner list is a set of
    interchangeable segment ids (the same idea at different providers)."""
    gold = case.expected.get("audience_segments")
    chosen = mapping.segment_ids()
    known_gaps = case.expected.get("audience_uncovered_contains", [])
    checks = [
        Check(
            "map_audience",
            "every id exists in the catalog and its provider is allowed",
            not mapping.rejected,
            "; ".join(f"{r.segment_id} ({r.reason})" for r in mapping.rejected[:3]),
        )
    ]
    if known_gaps:  # a trait nothing in the catalog covers must be reported, not dropped or stretched
        reported = " ".join(norm_name(u.trait) for u in mapping.uncovered)
        unreported = [g for g in known_gaps if norm_name(g) not in reported]
        checks.append(Check("map_audience", "reports the traits no segment covers",
                            not unreported, ", ".join(unreported)))
    if gold is None:
        return checks
    found = [g for g in gold if any(i in chosen for i in g)]
    # required groups must be found; "acceptable" extras are defensible picks (the RFP is richer
    # than the simplified gold) and are not penalized; anything else counts against precision
    wanted_ids = {i for g in gold for i in g} | set(case.expected.get("audience_segments_acceptable", []))
    useful = [i for i in chosen if i in wanted_ids]
    precision = len(useful) / len(chosen) if chosen else 0.0
    missing = [g[0] for g in gold if g not in found]
    checks.append(
        Check(
            "map_audience",
            "finds every wanted segment (recall)",
            len(found) == len(gold),
            f"recall {len(found)}/{len(gold)}" + (f"; missing {', '.join(missing)}" if missing else ""),
        )
    )
    checks.append(
        Check(
            "map_audience",
            f"at least {MIN_PRECISION:.0%} of chosen segments are wanted (precision)",
            precision >= MIN_PRECISION,
            f"precision {precision:.0%}",
        )
    )
    return checks


def _rule_key(kind: str, values) -> tuple:
    return (kind, tuple(sorted(norm_name(v) for v in values)))


def compile_checks(case: CompileCase, compiled: Compiled) -> list[Check]:
    """Score a compilation against the labeled rules. A rule is identified by its type and
    values; hard vs soft is scored separately so a misread preference shows up on its own."""
    expected = {_rule_key(r["type"], r["values"]): r["strength"] for r in case.rules}
    ambiguous = {_rule_key(r["type"], r["values"]) for r in case.rules if r.get("ambiguous")}
    got = {_rule_key(p.rule.type, p.rule.values): p for p in compiled.proposed}
    missing = [k for k in expected if k not in got]
    invented = [k for k in got if k not in expected]
    # A genuinely ambiguous rule may be read either way, but only if the note flags it for the reviewer.
    wrong = [k for k in expected if k in got and got[k].rule.strength != expected[k]
             and not (k in ambiguous and got[k].note)]
    unsupported_text = " ".join(norm_name(u.quote) for u in compiled.unsupported)
    unreported = [s for s in case.unsupported_contains if norm_name(s) not in unsupported_text]
    show = lambda keys: "; ".join(f"{k[0]} {list(k[1])}" for k in keys)  # noqa: E731
    return [
        Check("compile_rules", "every proposal is valid (verbatim quote, names in the document)",
              not compiled.rejected, "; ".join(r.reason for r in compiled.rejected[:3])),
        Check("compile_rules", "finds every expected rule", not missing, show(missing)),
        Check("compile_rules", "invents no rule", not invented, show(invented)),
        Check("compile_rules", "hard vs soft classified correctly", not wrong,
              "; ".join(f"{k[0]} {list(k[1])} should be {expected[k]}" for k in wrong)),
        Check("compile_rules", "statements it cannot express are surfaced, not lost", not unreported,
              ", ".join(unreported)),
    ]


def run_compile_case(case: CompileCase, client: ModelClient) -> list[Check]:
    try:
        compiled = compile_rules(case.text, case.kind, client)
    except Exception as err:  # noqa: BLE001 - report any failure as a result
        return [Check("compile_rules", "the compile call completed", False, f"{type(err).__name__}: {err}")]
    return compile_checks(case, compiled)


# Free-text fields code cannot grade, and the task each belongs to.
JUDGED_FIELDS = {
    "goal_metric": "resolve_goal",
    "target_audience": "resolve_audience",
    "buying_preferences": "extract_candidates",
    "audience_provider_restriction": "extract_candidates",
}


MAPPING_JUDGE_NAMES = {
    "relevant": "[judge] every chosen segment is called for by the description",
    "covered": "[judge] every trait is covered, or the rationale says it is not",
    "rationale_true": "[judge] the rationales are accurate",
}


def _field_judge_name(field: str) -> str:
    return f"[judge] {field} values are supported by their quotes"


def unrun_judge_checks(extraction: Extraction, mapping: AudienceMapping | None) -> list[Check]:
    """The judge checks that WOULD run on this output, listed but not run (ran=False). Lets a screen
    show what a judge grades even when no judge is available. Mirrors judge_checks."""
    note = "Needs a judge model."
    checks = [Check(task, _field_judge_name(field), False, note, ran=False)
              for field, task in JUDGED_FIELDS.items() if extraction.get(field, [])]
    if mapping is not None and mapping.selections:
        checks += [Check("map_audience", name, False, note, ran=False) for name in MAPPING_JUDGE_NAMES.values()]
    return checks


def _show(value) -> str:
    return "; ".join(map(str, value)) if isinstance(value, list) else str(value)


def judge_checks(
    extraction: Extraction, mapping: AudienceMapping | None, descriptions: list[str], judge_client: ModelClient
) -> list[Check]:
    """Judge-graded checks, added beside the code-graded ones, never instead of them. Each is
    labeled [judge]. If the judge cannot grade (a call error, a malformed reply) the check FAILS
    with that reason: an ungraded output is never a pass."""
    checks: list[Check] = []

    for field, task in JUDGED_FIELDS.items():
        cands = extraction.get(field, [])
        if not cands:
            continue
        name = _field_judge_name(field)
        material = "\n\n".join(
            f"### Candidate {i}\n" + faithfulness_material(field, c.source, _show(c.value), c.quote)
            for i, c in enumerate(cands)
        )
        criteria = [Criterion(f"supported_{i}", f"Candidate {i}: {FAITHFUL.text}") for i in range(len(cands))]
        try:
            verdicts = judge(material, criteria, judge_client)
        except Exception as err:  # noqa: BLE001
            checks.append(Check(task, name, False, f"could not be graded: {type(err).__name__}: {err}"))
            continue
        bad = [f"candidate {i}: {v.reason}" for i, v in enumerate(verdicts) if not v.passed]
        checks.append(Check(task, name, not bad, "; ".join(bad)))

    if mapping is not None and mapping.selections:
        material = mapping_material(
            descriptions,
            [{"description": s.description, "segment": f"{s.segment.name} · {s.segment.provider}",
              "rationale": s.rationale} for s in mapping.selections],
            [{"description": u.description, "trait": u.trait} for u in mapping.uncovered],
        )
        names = MAPPING_JUDGE_NAMES
        try:
            verdicts = judge(material, list(MAPPING_CRITERIA), judge_client)
        except Exception as err:  # noqa: BLE001
            checks.append(Check("map_audience", "[judge] the mapping could be graded", False,
                                f"could not be graded: {type(err).__name__}: {err}"))
        else:
            checks += [Check("map_audience", names[v.criterion], v.passed, "" if v.passed else v.reason)
                       for v in verdicts]
    return checks


def run_case(
    case: Case,
    client: ModelClient,
    catalog: AudienceCatalog | None = None,
    judge_client: ModelClient | None = None,
    list_unrun_judge: bool = False,
) -> list[Check]:
    """Extract with `client`, map the audience when the case expects segments, then run
    every check. A model failure is a failed check rather than a crash, so one bad case
    does not stop the run."""
    try:
        extraction = extract_intent(case.bundle, client)
    except Exception as err:  # noqa: BLE001 - report any failure as a result
        return gather_checks(case) + [
            Check("extract_candidates", "the model call completed", False, f"{type(err).__name__}: {err}")
        ]
    mapping = None
    publisher_mapping = None
    extra: list[Check] = []
    if "audience_segments" in case.expected:
        reconciled = reconcile(extraction)
        constraints = constraints_for_case(case, reconciled)
        try:
            mapping = map_audience(
                reconciled["target_audience"].value or [],
                (catalog or FakeAudienceCatalog()).segments(),
                constraints.allowed_providers,
                client,
            )
        except Exception as err:  # noqa: BLE001
            extra.append(Check("map_audience", "the mapping step completed", False, f"{type(err).__name__}: {err}"))
    reconciled = reconcile(extraction)
    try:
        publisher_mapping = map_publishers(
            reconciled["restricted_publishers"].value or [],
            FakePublisherCatalog().publishers(),
            client,
        )
    except Exception as err:  # noqa: BLE001
        extra.append(Check("map_publishers", "the mapping step completed", False, f"{type(err).__name__}: {err}"))
    result = checks_for(case, extraction, mapping, publisher_mapping) + extra
    if judge_client is not None:
        descriptions = reconcile(extraction)["target_audience"].value or []
        result += judge_checks(extraction, mapping, descriptions, judge_client)
    elif list_unrun_judge:  # a screen wants to show what a judge would grade; the grid never asks
        result += unrun_judge_checks(extraction, mapping)
    return result


# ---- the grid --------------------------------------------------------------


def task_result(checks: list[Check], task_id: str) -> tuple[int, int] | None:
    """(passed, total) for a task, or None when it has no checks."""
    mine = [c for c in checks if c.task == task_id and c.ran]
    if not mine:
        return None
    return sum(c.passed for c in mine), len(mine)


def uncovered_tasks(results: dict[str, list[Check]]) -> list[str]:
    return [t for t in TASK_IDS if all(task_result(c, t) is None for c in results.values())]


def format_grid(results: dict[str, list[Check]]) -> str:
    """Tasks down the side, cases across the top; each cell is pass, FAIL or '-'."""
    cases = list(results)

    def cell(case: str, task_id: str) -> str:
        r = task_result(results[case], task_id)
        if r is None:
            return "-"
        return f"pass {r[0]}/{r[1]}" if r[0] == r[1] else f"FAIL {r[0]}/{r[1]}"

    rows = [["Task", "Phase", *cases]]
    rows += [[t.name, t.phase, *(cell(c, t.id) for c in cases)] for t in TASKS]
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    names = {t.id: t.name for t in TASKS}
    gaps = uncovered_tasks(results)
    lines.append("")
    lines.append(f"Covered: {len(TASKS) - len(gaps)} of {len(TASKS)} tasks.")
    if gaps:
        lines.append("Not covered yet: " + ", ".join(names[g] for g in gaps))
    return "\n".join(lines)


def failures(results: dict[str, list[Check]]) -> list[str]:
    names = {t.id: t.name for t in TASKS}
    return [
        f"{case}: {names[c.task]}: {c.name}" + (f" ({c.detail})" if c.detail else "")
        for case, checks in results.items()
        for c in checks
        if c.ran and not c.passed
    ]
