"""Dummy media plan, for illustration only.

Every number here is made up and deterministic. It is NOT built from real
inventory, pricing, forecasts or an optimizer; those pipes connect later (Job 2).
What it does use for real is the confirmed intent: the total budget is split
across a fictional publisher list so it always adds up exactly, and restricted
publishers are filtered out in code, never by a model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from planner.commitments import Commitment, Floor, floors_for
from planner.names import norm_name as _norm
from planner.rules import Constraints
from planner.summarize import LABELS, format_value

# Overlap between publishers: total unique reach is less than the sum of the lines.
DEDUPE = 0.82
FIELD_ORDER = (
    "advertiser",
    "budget_usd",
    "budget_tiers",
    "timeframe",
    "goal_metric",
    "target_audience",
    "restricted_publishers",
    "audience_provider_restriction",
    "buying_preferences",
)


class PlanError(ValueError):
    """The confirmed intent is not enough to draft a plan."""


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    kind: str
    weight: float  # relative share of budget
    cpm: float
    frequency: float  # average impressions per reached household


# Fictional. The three restricted names are the ones in the sample RFP, so the
# exclusion is visible in the demo.
CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry("Northlight Streaming", "Premium SVOD", 0.24, 30.0, 3.2),
    CatalogEntry("Vortex Stream", "Premium SVOD", 0.18, 29.0, 3.0),
    CatalogEntry("Summit Network Apps", "Network / vMVPD", 0.16, 26.0, 2.9),
    CatalogEntry("Hollow Peak Media", "Network / vMVPD", 0.12, 25.0, 2.8),
    CatalogEntry("TrailCast FAST", "FAST", 0.14, 18.0, 4.4),
    CatalogEntry("Open Road Channels", "FAST", 0.08, 16.0, 4.8),
    CatalogEntry("Arena Live", "Live sports", 0.12, 34.0, 2.6),
    CatalogEntry("Dispatch Now News Network", "Live news", 0.08, 27.0, 3.1),
    CatalogEntry("Shoppable CTV Exchange", "Performance CTV", 0.10, 24.0, 3.6),
)


@dataclass(frozen=True)
class PlanLine:
    publisher: str
    kind: str
    budget: int
    share: float
    impressions: float
    reach: float  # unique households
    frequency: float
    cpm: float = 0.0  # dollars per thousand impressions; budget = impressions x cpm / 1000
    buying_model: str = "Guaranteed"  # every line is labeled Guaranteed for now
    committed: float = 0.0  # existing commitment dollars this line must at least cover
    deal_types: tuple[str, ...] = ()  # the deal types of those commitments (PG, DIO)


@dataclass(frozen=True)
class Plan:
    lines: tuple[PlanLine, ...]
    total_budget: int
    total_impressions: float
    total_reach: float  # deduplicated
    blended_frequency: float
    excluded: tuple[str, ...]
    unplaced: tuple[str, ...] = ()  # commitment publishers we have no catalog entry for

    @property
    def blended_cpm(self) -> float:
        """Total budget per thousand impressions across every line."""
        return self.total_budget / self.total_impressions * 1000

    def unplaced_keys(self) -> set[str]:
        return {_norm(n) for n in self.unplaced}


def allocate(total: int, weights: list[float], floors: list[float]) -> list[float]:
    """Split `total` by weight, but give line i at least floors[i]. A line whose weighted
    share falls below its floor is pinned at the floor and the rest is re-split among the
    others, repeating until every line meets its floor."""
    pinned: dict[int, float] = {}
    while True:
        free = [i for i in range(len(weights)) if i not in pinned]
        rest = total - sum(pinned.values())
        weight_sum = sum(weights[i] for i in free)
        shares = {i: rest * weights[i] / weight_sum for i in free} if free else {}
        newly = [i for i in free if floors[i] > shares[i]]
        if not newly:
            break
        for i in newly:
            pinned[i] = floors[i]
    return [pinned[i] if i in pinned else shares[i] for i in range(len(weights))]


def build_dummy_plan(
    values: dict[str, Any],
    catalog: tuple[CatalogEntry, ...] = CATALOG,
    constraints: Constraints | None = None,
    commitments: "tuple[Commitment, ...] | list[Commitment]" = (),
) -> Plan:
    """With `constraints`, exactly the publishers it currently enforces are left out
    (hard rules, plus soft rules the user hasn't overridden). Without it, only the
    user's own restricted publishers are.

    `commitments` (active in the timeframe) are budget floors: each committed publisher
    gets at least its remaining amount, and the rest of the budget is split across all
    eligible publishers as usual. A commitment with a publisher we can't place (not in
    the catalog, or excluded) is listed in `unplaced` instead of silently dropped."""
    budget = values.get("budget_usd")
    if not isinstance(budget, (int, float)) or isinstance(budget, bool) or budget <= 0:
        raise PlanError("I still need a budget before I can draft a plan.")
    total = int(round(budget))

    if constraints is not None:
        restricted = constraints.enforced_names()
    else:
        restricted = {_norm(p) for p in values.get("restricted_publishers") or []}
    eligible = [e for e in catalog if _norm(e.name) not in restricted]
    excluded = tuple(e.name for e in catalog if _norm(e.name) in restricted)
    if not eligible:
        raise PlanError("Every publisher I know about is excluded by your restrictions.")

    floors: dict[str, Floor] = {}
    unplaced: list[str] = []
    eligible_names = {_norm(e.name) for e in eligible}
    for floor in floors_for(commitments):
        if _norm(floor.publisher) in eligible_names:
            floors[_norm(floor.publisher)] = floor
        else:
            unplaced.append(floor.publisher)
    floor_total = sum(f.amount for f in floors.values())
    if floor_total > total:
        raise PlanError(
            f"Your existing commitments add up to {money(floor_total)}, which is more than the "
            f"{money(total)} budget, so I can't fit them."
        )

    weights = [e.weight for e in eligible]
    floor_amounts = [floors[_norm(e.name)].amount if _norm(e.name) in floors else 0.0 for e in eligible]
    raw = allocate(total, weights, floor_amounts)
    step = 1000 if total >= 50_000 else 100
    budgets = [
        int(max(round(share / step) * step, round(fl))) if fl else int(round(share / step) * step)
        for share, fl in zip(raw, floor_amounts)
    ]
    # make it add up exactly, adjusting the line with the most room above its floor
    slack = [b - fl for b, fl in zip(budgets, floor_amounts)]
    budgets[slack.index(max(slack))] += total - sum(budgets)

    lines = []
    for entry, line_budget in sorted(zip(eligible, budgets), key=lambda p: -p[1]):
        floor = floors.get(_norm(entry.name))
        impressions = line_budget / entry.cpm * 1000
        lines.append(
            PlanLine(
                publisher=entry.name,
                kind=entry.kind,
                budget=line_budget,
                share=line_budget / total,
                impressions=impressions,
                reach=impressions / entry.frequency,
                frequency=entry.frequency,
                cpm=entry.cpm,
                committed=floor.amount if floor else 0.0,
                deal_types=floor.deal_types if floor else (),
            )
        )

    total_impressions = sum(line.impressions for line in lines)
    total_reach = sum(line.reach for line in lines) * DEDUPE
    return Plan(
        lines=tuple(lines),
        total_budget=total,
        total_impressions=total_impressions,
        total_reach=total_reach,
        blended_frequency=total_impressions / total_reach,
        excluded=excluded,
        unplaced=tuple(unplaced),
    )


# ---- formatting ------------------------------------------------------------


def money(amount: float) -> str:
    return f"${amount:,.0f}"


def households(count: float) -> str:
    return f"{count / 1_000_000:.2f}M" if count >= 1_000_000 else f"{count / 1000:.0f}K"


def impressions_text(count: float) -> str:
    return f"{count / 1_000_000:.2f}M" if count >= 1_000_000 else f"{count / 1000:.0f}K"


def cpm_text(cpm: float) -> str:
    return f"${cpm:,.2f}"


def buying_model_text(line: PlanLine) -> str:
    if line.committed:
        return f"{line.buying_model} ({'/'.join(line.deal_types)}, {money(line.committed)} committed)"
    return line.buying_model


def plan_table_markdown(plan: Plan) -> str:
    rows = ["| Publisher | Type | Buying model | Budget | CPM | Impressions | Share | "
            "Unique reach (HH) | Avg frequency |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for line in plan.lines:
        rows.append(
            f"| {line.publisher} | {line.kind} | {buying_model_text(line)} | {money(line.budget)} | "
            f"{cpm_text(line.cpm)} | {impressions_text(line.impressions)} | "
            f"{line.share:.0%} | {households(line.reach)} | {line.frequency:.1f}x |"
        )
    rows.append(
        f"| **Total** | | | **{money(plan.total_budget)}** | **{cpm_text(plan.blended_cpm)}** (blended) | "
        f"**{impressions_text(plan.total_impressions)}** | **100%** | "
        f"**{households(plan.total_reach)}** (deduplicated) | **{plan.blended_frequency:.1f}x** |"
    )
    return "\n".join(rows)


def summary_rows(values: dict[str, Any]) -> list[tuple[str, str]]:
    """Label and text for each gathered detail, for the summary above the plan."""
    rows = []
    for field in FIELD_ORDER:
        value = values.get(field)
        if field == "budget_tiers" and not value:
            continue  # only shown when the request actually offered tiers
        text = "not stated" if value in (None, [], "") else format_value(field, value)
        rows.append((LABELS[field], text))
    return rows
