"""The system tasks from the PRD's Planning table, one entry per row.

Each task has a stable id (a slug, so editing the doc's row order never breaks the
code), a name that mirrors the doc row, and a phase. Evals are tagged with these ids,
so the eval grid is the doc's table made executable.

Phases group tasks; they do not prescribe an order. What each task depends on is
stated in the doc's "Context needed first" column.

Keep this list in step with the doc by hand: add a task here when a row is added there.
"""

from __future__ import annotations

from dataclasses import dataclass

GATHER, INTERPRET, RESOLVE, CONFIRM = "Gather", "Interpret", "Resolve", "Confirm"
PHASES_IN_ORDER = (GATHER, INTERPRET, RESOLVE, CONFIRM)


@dataclass(frozen=True)
class Task:
    id: str
    name: str
    phase: str


TASKS: tuple[Task, ...] = (
    Task("read_rfp", "Read the uploaded brief or RFP", GATHER),
    Task("load_guidelines", "Load advertiser and brand guidelines", GATHER),
    Task("load_agency_rules", "Load agency rules", GATHER),
    Task("compile_rules", "Compile guideline and agency-rule prose into rules (at upload)", GATHER),
    Task("load_commitments", "Load existing commitments", GATHER),
    Task("extract_candidates", "Extract candidate values from chat and RFP", INTERPRET),
    Task("reconcile_candidates", "Reconcile candidates across sources", INTERPRET),
    Task("resolve_goal", "Resolve the goal", RESOLVE),
    Task("resolve_budget", "Resolve the budget", RESOLVE),
    Task("resolve_flight_dates", "Resolve the flight dates", RESOLVE),
    Task("resolve_audience", "Resolve the audience in plain language", RESOLVE),
    Task("map_audience", "Map the audience to catalog segments", RESOLVE),
    Task("map_publishers", "Map restricted publishers to catalog entries", RESOLVE),
    Task("identify_tiers", "Identify budget tiers or scenarios", RESOLVE),
    Task("compose_constraints", "Compose constraints", RESOLVE),
    Task("confirm_summary", "Confirm the summary with the user", CONFIRM),
)

TASK_IDS: tuple[str, ...] = tuple(t.id for t in TASKS)
