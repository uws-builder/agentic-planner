"""Basic demo UI: three sequential screens for building a media plan.

Run:  .venv/bin/streamlit run app.py   (from the repo root; see app.py for why)

  1. Input    your message and RFP/brief, then "Build media plan"
              (the agent visibly thinks, then moves you to screen 2)
  2. Verify   what the agent understood, with choices where it needs you,
              then "Create media plan"
  3. Plan     the summary of what we planned for, and the draft plan

Back buttons keep what you entered and chose. A thin layer over the planner
package; no logic lives here that isn't in a tested module. Demo mode replays
a saved extraction (free, repeatable). Real mode calls the model with the key
from .env. Backend details are hidden unless "Show debug details" is on.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from planner.audiences import Segment, map_audience, visible_segments
from planner.cases import Case, discover_case_dirs, discover_compile_dirs, load_case, load_compile_case
from planner.commitments import active_in, floors_for, timeframe_dates
from planner.compile import (
    AGENCY,
    BRAND,
    KINDS,
    Decision,
    apply_review,
    compile_rules,
    to_agency_rule_set,
    to_guideline_set,
)
from planner.config import load_env
from planner.context import build_context
from planner.demo import DEMO_CASES, compile_client, has_canned, scripted_client
from planner.checks import judge_checks
from planner.eval_report import (
    check_rows,
    expected_for_display,
    free_eval,
    inputs_match_case,
    live_eval,
    summary as eval_summary,
    task_rows,
    with_judge_results,
)
from planner.judge import make_judge_client
from planner.model import AnthropicClient, ModelCallError
from planner.names import norm_name
from planner.publishers import Publisher, exclusion_names, map_publishers
from planner.plan import PlanError, build_dummy_plan, plan_table_markdown, summary_rows
from planner.resolve import options_for, resolve
from planner.rules import BLOCKER, INFO, WARNING, Constraints, compose_constraints, validate_plan
from planner.schema import FIELDS, SCHEMA_VERSION
from planner.services import (
    FakeAgencyRules,
    FakeAudienceCatalog,
    FakeCommitments,
    FakeGuidelines,
    FakePublisherCatalog,
    OverridingAgencyRules,
    OverridingGuidelines,
)
from planner.tasks import TASKS
from planner.summarize import (
    LABELS,
    NEEDS_INPUT,
    check_quotes,
    extract_intent,
    format_value,
    item_texts,
    reconcile,
)

load_env()
# The plan table has nine columns, so the Plan screen uses the full page width; the other
# screens stay narrow so the text reads comfortably.
st.set_page_config(
    page_title="Agentic Media Planner",
    page_icon="📺",
    layout="wide" if st.session_state.get("phase") == "plan" else "centered",
)

DEMO, REAL = "Demo (canned response)", "Real model"
# The real model is only offered when an API key is configured, and never when the copy is
# marked demo-only (PLANNER_DEMO_ONLY=1, which hosted demos set). A hosted copy has no key,
# so it can only replay saved replies; it can never spend anyone's key.
DEMO_ONLY = os.environ.get("PLANNER_DEMO_ONLY", "").strip().lower() in ("1", "true", "yes")
REAL_AVAILABLE = not DEMO_ONLY and bool(os.environ.get("ANTHROPIC_API_KEY"))
BLANK = "(blank: type your own)"
DEFAULT_ADVERTISER = {
    "advertiser_id": "adv_summit_ridge",
    "agency_id": "agy_peak_media",
    "name": "Summit Ridge Outdoors",
    "category": "Outdoor retail",
}
# Demo mode replays instantly, so pause between "thinking" lines to make it visible.
# Set PLANNER_DEMO_DELAY=0 to skip (the tests do).
DEMO_DELAY = float(os.environ.get("PLANNER_DEMO_DELAY", "1.6"))
STEPS = ("Input", "Verify", "Plan")


@st.cache_resource
def load_cases() -> dict[str, Case]:
    return {d.name: load_case(d) for d in discover_case_dirs()}


CASES = load_cases()


def demo_names() -> list[str]:
    """Cases demo mode can replay: the two Summit Ridge ones first, then any other case
    that has a canned reply."""
    extra = sorted(n for n in CASES if has_canned(n) and n not in DEMO_CASES)
    return list(DEMO_CASES) + extra


# ---- state -----------------------------------------------------------------


def reset_all() -> None:
    """Back to a clean screen 1 with nothing remembered."""
    for key in ("phase", "submitted", "run", "run_sig", "saved_choices", "saved_overrides",
                "saved_segments", "saved_tiers", "saved_publishers", "draft_chat", "pdf_choice", "error",
                "reviewed_guidelines", "reviewed_agency", "compiled", "rules_message"):
        st.session_state.pop(key, None)
    for key in [k for k in st.session_state if str(k).startswith("choice_")]:
        del st.session_state[key]
    st.session_state.pop("chat_text", None)


def on_example_change() -> None:
    name = st.session_state["case_name"]
    reset_all()
    st.session_state["chat_text"] = CASES[name].bundle.chat_text if name in CASES else ""
    st.session_state["draft_chat"] = st.session_state["chat_text"]


def go(phase: str) -> None:
    st.session_state["phase"] = phase


if "case_name" not in st.session_state:
    st.session_state["case_name"] = DEMO_CASES[0]
st.session_state.setdefault("mode", DEMO)
st.session_state.setdefault("phase", "input")
st.session_state.setdefault("saved_choices", {})


def signature(sub: dict[str, Any]) -> tuple:
    # reviewed rules change what a run means, so they are part of what makes two runs the same
    reviewed = (tuple(sorted(sub.get("reviewed_guidelines", {}))), tuple(sorted(sub.get("reviewed_agency", {}))),
                sub.get("rules_version", 0))
    return (sub["mode"], sub["case_name"], sub["chat_text"], sub["pdf_path"], reviewed)


# ---- pipeline --------------------------------------------------------------


def run_pipeline(sub: dict[str, Any]) -> dict[str, Any]:
    timings: dict[str, float] = {}
    t = time.perf_counter()
    bundle = build_context(
        sub["chat_text"],
        pdf_path=sub["pdf_path"],
        advertiser=sub["advertiser"],
        commitments_service=FakeCommitments(),
        guideline_store=OverridingGuidelines(FakeGuidelines(), sub.get("reviewed_guidelines", {})),
        agency_store=OverridingAgencyRules(FakeAgencyRules(), sub.get("reviewed_agency", {})),
    )
    timings["gather"] = time.perf_counter() - t

    if sub["mode"] == DEMO:
        client = scripted_client(sub["case_name"])
    else:
        client = AnthropicClient()
    t = time.perf_counter()
    extraction = extract_intent(bundle, client)
    timings["extract"] = time.perf_counter() - t

    t = time.perf_counter()
    problems = check_quotes(extraction, bundle)
    timings["verify"] = time.perf_counter() - t
    t = time.perf_counter()
    reconciled = reconcile(extraction)
    timings["reconcile"] = time.perf_counter() - t

    # Map the audience to catalog segments. Providers don't depend on the user's choices,
    # so this can run now. If it fails the plan can still go ahead: unknown is a warning.
    t = time.perf_counter()
    allowed = compose_constraints(guidelines=bundle.guidelines, agency_rules=bundle.agency_rules).allowed_providers
    mapping, visible, mapping_error = None, [], None
    try:
        catalog = FakeAudienceCatalog().segments()
        visible = visible_segments(catalog, allowed)
        mapping = map_audience(reconciled["target_audience"].value or [], catalog, allowed, client)
    except Exception as err:  # noqa: BLE001 - any failure here is a warning, not a crash
        mapping_error = f"{type(err).__name__}: {err}"
    timings["map"] = time.perf_counter() - t

    # Match the publishers the planner said not to run on to catalog entries. The names as
    # given stay excluded regardless, so a failure here only means less widening.
    publisher_catalog: list[Publisher] = []
    publisher_mapping, publisher_error = None, None
    try:
        publisher_catalog = FakePublisherCatalog().publishers()
        publisher_mapping = map_publishers(
            reconciled["restricted_publishers"].value or [], publisher_catalog, client
        )
    except Exception as err:  # noqa: BLE001 - any failure here is a warning, not a crash
        publisher_error = f"{type(err).__name__}: {err}"

    # In real mode on a case's own request, also grade the output with a judge model, once per run.
    # A judge failure is a note in the evals panel, never a failed run.
    judged, judge_error = None, None
    graded_case = CASES.get(sub["case_name"])
    if sub["mode"] == REAL and graded_case is not None and inputs_match_case(
            sub["chat_text"], sub["pdf_path"], graded_case):
        t = time.perf_counter()
        try:
            judged = judge_checks(
                extraction,
                mapping if "audience_segments" in graded_case.expected else None,
                reconciled["target_audience"].value or [],
                make_judge_client(),
            )
        except Exception as err:  # noqa: BLE001
            judge_error = f"{type(err).__name__}: {err}"
        timings["judge"] = time.perf_counter() - t

    usage = getattr(client, "last_usage", None)
    return {
        "judged": judged,
        "judge_error": judge_error,
        "publisher_mapping": publisher_mapping,
        "publisher_catalog": publisher_catalog,
        "publisher_error": publisher_error,
        "mapping": mapping,
        "visible_segments": visible,
        "allowed_providers": allowed,
        "mapping_error": mapping_error,
        "bundle": bundle,
        "extraction": extraction,
        "problems": problems,
        "reconciled": reconciled,
        "timings": timings,
        "tokens": f"{usage.input_tokens:,} in / {usage.output_tokens:,} out" if usage else None,
    }


# ---- sidebar ---------------------------------------------------------------

with st.sidebar:
    st.header("Setup")
    mode = st.radio("Model", [DEMO, REAL] if REAL_AVAILABLE else [DEMO], key="mode", on_change=reset_all)
    if not REAL_AVAILABLE:
        st.caption(
            "Demo only: this copy replays saved replies and never calls a model."
            if DEMO_ONLY
            else "Real model is off. Add `ANTHROPIC_API_KEY` to `.env` to turn it on."
        )
    names = demo_names() if mode == DEMO else list(CASES) + [BLANK]
    if st.session_state["case_name"] not in names:
        st.session_state["case_name"] = names[0]
    st.selectbox("Example case", names, key="case_name", on_change=on_example_change)
    if mode == DEMO:
        st.caption("Replays a saved extraction. Free and repeatable; inputs are locked.")
    else:
        has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
        st.caption(
            "Calls the model with your key from `.env`."
            if has_key
            else "⚠️ No `ANTHROPIC_API_KEY` found. Add it to `.env`."
        )
    st.checkbox("Show debug details", key="debug")
    st.button("Add rules from a document", key="open_rules", on_click=go, args=("rules",))
    st.button("Start over", key="start_over", on_click=reset_all)
    st.divider()
    st.caption(f"Extraction schema v{SCHEMA_VERSION}")

case = CASES.get(st.session_state["case_name"])
advertiser = case.bundle.advertiser if case else DEFAULT_ADVERTISER
phase = st.session_state["phase"]

st.title("📺 Agentic Media Planner")


def step_indicator(current: int) -> None:
    parts = []
    for i, name in enumerate(STEPS, start=1):
        if i < current:
            parts.append(f"✓ {name}")
        elif i == current:
            parts.append(f"**● {i}. {name}**")
        else:
            parts.append(f"○ {i}. {name}")
    st.caption("  ›  ".join(parts))


# ---- shared pieces ---------------------------------------------------------


def render_cards(reconciled, saved: dict[str, int | None]) -> dict[str, int | None]:
    """One card per field, needing-input items first. Returns the user's choices."""
    choices: dict[str, int | None] = {}
    # sorted() is stable, so the normal field order is kept within each group.
    for field in sorted(FIELDS, key=lambda f: reconciled[f].status not in NEEDS_INPUT):
        result = reconciled[field]
        label = LABELS[field]
        with st.container(border=True):
            head, body = st.columns([1, 3])
            if result.status == "settled":
                head.markdown(f"✅ **{label}**")
                value = result.value
                body.markdown("\n\n".join(item_texts(field, value)) if isinstance(value, list)
                              else format_value(field, value))
                sources = ", ".join(sorted({c.source for c in result.candidates}))
                body.caption(f"from {sources}")
            elif result.status == "missing":
                head.markdown(f"➖ **{label}**")
                body.markdown("_not stated_")
            else:
                head.markdown(f"⚠️ **{label}**")
                why = ("The sources disagree." if result.status == "conflict"
                       else "I found several; the plan needs one.")
                body.markdown(f"**{why}**")
                options = options_for(result)
                labels = [o.label for o in options]
                picked = body.radio("Which should I use?", labels, index=saved.get(field),
                                    key=f"choice_{field}", label_visibility="collapsed")
                choices[field] = labels.index(picked) if picked in labels else None
            if result.candidates:
                with body.expander("Evidence"):
                    for c in result.candidates:
                        st.markdown(f"**{c.source}**: “{c.quote}”")
                        if c.note:
                            st.caption(f"note: {c.note}")
    return choices


def debug_panel(run: dict[str, Any]) -> None:
    timings = run["timings"]
    st.caption(
        "Debug · gather {g:.0f} ms (deterministic) · extract {e:.2f} s (model){t} · "
        "verify quotes {v:.0f} ms · reconcile {r:.0f} ms · map audience {m:.2f} s".format(
            g=timings["gather"] * 1000, e=timings["extract"],
            t=f" · {run['tokens']}" if run["tokens"] else "",
            v=timings["verify"] * 1000, r=timings["reconcile"] * 1000, m=timings["map"])
    )
    if run["publisher_mapping"] is not None and run["publisher_mapping"].rejected:
        st.caption("Publisher ids the harness rejected: " + "; ".join(
            f"{r.publisher_id} ({r.reason})" for r in run["publisher_mapping"].rejected))
    if run["mapping"] is not None and run["mapping"].rejected:
        st.caption("Audience ids the harness rejected: " + "; ".join(
            f"{r.segment_id} ({r.reason})" for r in run["mapping"].rejected))
    bundle = run["bundle"]
    guidelines = bundle.guidelines
    st.caption(
        "Looked up by advertiser ID: "
        + (f"{len(bundle.commitments)} commitment(s)" if bundle.commitments is not None
           else "commitments unavailable")
        + "; "
        + (f"guidelines '{guidelines.document_name}' v{guidelines.version} "
           f"({len(guidelines.rules)} rules)" if guidelines else "no guidelines")
        + "; "
        + (f"agency rules '{bundle.agency_rules.document_name}' ({len(bundle.agency_rules.rules)} rules)"
           if bundle.agency_rules else "no agency rules")
        + ". Not yet part of what the model reads."
    )
    t1, t2, t3 = st.tabs(["What the model saw", "Raw extraction", "Quote check"])
    with t1:
        st.code(run["bundle"].to_prompt_text(), language="markdown")
    with t2:
        st.json({f: [c.__dict__ for c in cs] for f, cs in run["extraction"].items()},
                expanded=False)
    with t3:
        if run["problems"]:
            for p in run["problems"]:
                st.warning(f"{p.field} / {p.source}: {p.reason}: “{p.quote[:90]}”")
        else:
            st.success("Every quote was found in the source it cites.")


# ---- screens ---------------------------------------------------------------
# Each screen is rendered inside one placeholder (root), so a new screen replaces the
# old one immediately instead of leaving it faded underneath while the script runs.

root = st.empty()


def screen_input() -> None:
    step_indicator(1)
    st.subheader("Tell me what you need")
    st.markdown("Add your message and your RFP or brief, and I'll read them and put "
                "together a media plan with you.")
    if st.session_state.get("error"):
        st.error(st.session_state["error"])
    if st.session_state.get("rules_message"):
        st.success(st.session_state["rules_message"])

    if "chat_text" not in st.session_state:  # widget state is dropped when you leave the screen
        st.session_state["chat_text"] = st.session_state.get(
            "draft_chat", case.bundle.chat_text if case else ""
        )
    with st.container(border=True):
        chat_text = st.text_area(
            "Your message",
            key="chat_text",
            height=120,
            disabled=(mode == DEMO),
            placeholder="e.g. I need a plan for Acme for Q1, $500,000 total. Don't run on Example News.",
        )
        pdf_path: str | None = None
        pdf_name: str | None = None
        if mode == DEMO:
            if case and case.bundle.pdf:
                pdf_path = case.bundle.pdf.source
                pdf_name = Path(pdf_path).name
                st.caption(f"📎 {pdf_name}")
        else:
            upload = st.file_uploader("RFP or brief (PDF), optional", type="pdf", key="pdf_upload")
            if upload is not None:
                tmp = Path(tempfile.mkdtemp()) / upload.name
                tmp.write_bytes(upload.getvalue())
                pdf_path, pdf_name = str(tmp), upload.name
                st.session_state["pdf_choice"] = (pdf_path, pdf_name)
            elif "pdf_choice" in st.session_state:
                pdf_path, pdf_name = st.session_state["pdf_choice"]
                st.caption(f"📎 Using {pdf_name} (uploaded earlier)")
            elif case and case.bundle.pdf:
                pdf_path = case.bundle.pdf.source
                pdf_name = Path(pdf_path).name
                st.caption(f"No upload: using the example brief, 📎 {pdf_name}")
        with st.expander("Advertiser from your session (stub)"):
            st.json(advertiser)

    if st.button("Build media plan", type="primary", key="build", disabled=not chat_text.strip()):
        sub = {
            "chat_text": chat_text,
            "pdf_path": pdf_path,
            "pdf_name": pdf_name,
            "advertiser": advertiser,
            "mode": mode,
            "case_name": st.session_state["case_name"],
            "reviewed_guidelines": dict(st.session_state.get("reviewed_guidelines", {})),
            "reviewed_agency": dict(st.session_state.get("reviewed_agency", {})),
            "rules_version": st.session_state.get("rules_version", 0),
        }
        st.session_state["draft_chat"] = chat_text
        st.session_state["submitted"] = sub
        st.session_state.pop("error", None)
        if "run" in st.session_state and st.session_state.get("run_sig") == signature(sub):
            st.session_state["phase"] = "verify"  # nothing changed: reuse, no second model call
        else:
            st.session_state.pop("run", None)
            st.session_state["saved_choices"] = {}
            st.session_state.pop("saved_segments", None)
            st.session_state.pop("saved_tiers", None)
            st.session_state.pop("saved_publishers", None)
            st.session_state["phase"] = "thinking"
        st.rerun()


def screen_thinking() -> None:
    """The agent thinks: the transition from screen 1 to screen 2."""
    sub = st.session_state["submitted"]
    step_indicator(1)
    st.subheader("Reading your request")
    failure = None
    with st.status("Thinking…", expanded=True) as status:
        try:
            st.write("Reading your message…")
            time.sleep(DEMO_DELAY * 0.4 if sub["mode"] == DEMO else 0)
            st.write("Reading your brief…" if sub["pdf_name"] else "Checking the details…")
            time.sleep(DEMO_DELAY * 0.35 if sub["mode"] == DEMO else 0)
            st.write("Checking it all against each other…")
            run = run_pipeline(sub)
            time.sleep(DEMO_DELAY * 0.25 if sub["mode"] == DEMO else 0)
            status.update(label="Done thinking", state="complete", expanded=False)
        except ModelCallError as err:
            failure = f"I couldn't run the model: {err}"
        except Exception as err:  # keep the demo friendly: show the error, let them retry
            failure = f"Something went wrong ({type(err).__name__}): {err}"
        if failure:
            status.update(label="Something went wrong", state="error", expanded=False)
    if failure:
        st.session_state["error"] = failure
        st.session_state["phase"] = "input"
    else:
        st.session_state["run"] = run
        st.session_state["run_sig"] = signature(sub)
        st.session_state["phase"] = "verify"
    st.rerun()


def active_commitments(run: dict[str, Any], resolved) -> list:
    start, end = timeframe_dates(resolved.values.get("timeframe"))
    return active_in(run["bundle"].commitments or [], start, end)


def constraints_for(run: dict[str, Any], resolved, overrides: set[str]) -> Constraints:
    """The rules the plan must follow: brand guidelines and agency rules, plus what the user
    said, plus existing commitments as budget floors."""
    bundle = run["bundle"]
    # With budget options, each option is checked against the floors when its plan is built.
    budget = None if resolved.values.get("budget_tiers") else resolved.values.get("budget_usd")
    return compose_constraints(
        guidelines=bundle.guidelines,
        agency_rules=bundle.agency_rules,
        user_exclusions=exclusion_names(
            resolved.values.get("restricted_publishers") or [], chosen_publishers(run)),
        overrides=overrides,
        commitments=active_commitments(run, resolved),
        budget=budget,
    )


def render_notice(notice) -> None:
    {BLOCKER: st.error, WARNING: st.warning, INFO: st.info}[notice.level](notice.text)


def render_rules(run: dict[str, Any], resolved) -> Constraints:
    """The 'Rules and restrictions' card (brand guidelines and agency rules). Hard rules are locked; soft ones can be included anyway
    (with a warning). Returns the constraints with the user's overrides applied."""
    saved: set[str] = set(st.session_state.get("saved_overrides", set()))
    base = constraints_for(run, resolved, set())
    if not (base.exclusions or base.allowed_providers):
        return base

    overrides: set[str] = set()
    st.markdown("**Rules and restrictions**")
    with st.container(border=True):
        hard = base.hard_exclusions()
        if hard:
            sources = sorted({s for e in hard for s in e.sources})
            st.markdown("🔒 **Won't run on:** " + ", ".join(e.publisher for e in hard))
            st.caption("From " + "; ".join(sources) + ". These can't be changed here.")
        if base.allowed_providers is not None:
            st.markdown("🔒 **Audience data:** only " + ", ".join(base.allowed_providers))
        for e in base.soft_exclusions():
            key = norm_name(e.publisher)
            if e.overridden:  # a commitment already pulled it in; the notice explains
                continue
            st.caption(f"{', '.join(e.sources).capitalize()} say to avoid {e.publisher}.")
            if st.checkbox(f"Include {e.publisher} anyway", value=key in saved,
                           key=f"override_{key}"):
                overrides.add(key)
        st.session_state["saved_overrides"] = overrides
        final = constraints_for(run, resolved, overrides)
        for notice in final.notices:
            render_notice(notice)
    return final


def tier_label(tier: dict[str, Any]) -> str:
    return f"{tier['label']}: ${tier['budget_usd']:,.0f}"


def chosen_tiers(resolved) -> list[dict[str, Any]]:
    """The budget tiers to plan: the user's selection, or every tier if untouched."""
    tiers = list(resolved.values.get("budget_tiers") or [])
    saved = st.session_state.get("saved_tiers")
    if saved is None:
        return tiers
    return [t for t in tiers if tier_label(t) in saved]


def render_tiers(resolved, floor_total: float = 0.0) -> bool:
    """Which of the offered budget tiers to plan (one plan each). True when ready to plan."""
    tiers = list(resolved.values.get("budget_tiers") or [])
    if not tiers:
        return True
    labels = [tier_label(t) for t in tiers]
    st.markdown("**Budget options**")
    with st.container(border=True):
        st.caption("Your request offered several budgets. I'll draft one plan for each you pick.")
        saved = st.session_state.get("saved_tiers")
        default = [l for l in (saved if saved is not None else labels) if l in labels]
        picked = st.multiselect("Plan these options", labels, default=default, key="tiers_choice")
        st.session_state["saved_tiers"] = picked
        for tier in tiers:
            if tier_label(tier) in picked and tier["budget_usd"] < floor_total:
                st.caption(f"⚠️ {tier_label(tier)} is below your existing commitments "
                           f"(${floor_total:,.0f}), so I can't plan that option.")
    if not picked:
        st.caption("Pick at least one budget option to continue.")
    return bool(picked)


def chosen_publishers(run: dict[str, Any]) -> list[Publisher]:
    """The catalog entries to exclude beyond the names as given: the planner's confirmed
    choice, or the mapping's picks if untouched."""
    options = {p.id: p for p in run["publisher_catalog"]}
    saved = st.session_state.get("saved_publishers")
    if saved is None:
        saved = run["publisher_mapping"].entity_ids() if run["publisher_mapping"] is not None else []
    return [options[i] for i in saved if i in options]


def render_publishers(run: dict[str, Any], names: list[str]) -> None:
    """The 'Publisher restrictions' card: what each name you gave refers to in our catalog,
    editable. The names as given are always excluded; this only adds catalog entries."""
    if not names:
        return
    st.markdown("**Publisher restrictions**")
    if run["publisher_error"] or run["publisher_mapping"] is None:
        st.warning("I couldn't check your restricted publishers against our catalog. I'm keeping "
                   "the names exactly as you gave them, but brands or properties that go by other "
                   "names may not be excluded.")
        return
    mapping = run["publisher_mapping"]
    options = {p.id: p for p in run["publisher_catalog"]}
    with st.container(border=True):
        for res in mapping.resolutions:
            st.markdown(f"“{res.requested}”")
            if not res.publishers:
                st.caption("Not in our catalog, so it can't appear in the plan. I'll keep it excluded anyway.")
                continue
            matched = ", ".join(p.name for p in res.publishers)
            if res.how == "exact":
                st.caption(f"Matches by name or alias: {matched}.")
            else:
                st.caption(f"{(res.rationale or 'Matched by the model').rstrip('.')}. Matched: {matched}.")
            if res.expanded:
                st.caption("It owns " + ", ".join(p.name for p in res.expanded)
                           + ", so those are excluded too.")
        saved = st.session_state.get("saved_publishers")
        default = [i for i in (saved if saved is not None else mapping.entity_ids()) if i in options]
        picked = st.multiselect(
            "Also exclude these catalog entries", list(options), default=default, key="publishers_choice",
            format_func=lambda i: f"{options[i].name} · {options[i].kind}",
        )
        st.session_state["saved_publishers"] = picked
        st.caption("The names you gave are always excluded. This adds the catalog entries they refer to.")


def chosen_segments(run: dict[str, Any]) -> list[Segment]:
    """The audience segments the user has confirmed (or the mapping's picks if untouched)."""
    options = {s.id: s for s in run["visible_segments"]}
    saved = st.session_state.get("saved_segments")
    if saved is None:
        saved = run["mapping"].segment_ids() if run["mapping"] is not None else []
    return [options[i] for i in saved if i in options]


def render_audience(run: dict[str, Any], descriptions: list[str]) -> bool:
    """The 'Audience segments' card: what each description maps to in our catalog, with
    the segments editable. Returns True when the choice is complete enough to plan."""
    if not descriptions:
        return True  # nothing was said about the audience, so there is nothing to confirm
    st.markdown("**Audience segments**")
    if run["mapping_error"] or run["mapping"] is None:
        st.warning("I couldn't match your audience to our catalog, so I haven't picked segments. "
                   "The plan will go ahead without them; please check the audience yourself.")
        return True
    mapping = run["mapping"]
    options = {s.id: s for s in run["visible_segments"]}
    with st.container(border=True):
        for desc in descriptions:
            picks = [s for s in mapping.selections if s.description == desc]
            st.markdown(f"“{desc}”")
            if picks:
                st.caption(picks[0].rationale)
            else:
                st.caption("⚠️ Nothing in the catalog fit this one. Add segments below if you know one.")
            gaps = [u.trait for u in mapping.uncovered if u.description == desc]
            if gaps:
                st.warning("Not covered by any catalog segment: " + "; ".join(gaps)
                           + ". Add a segment below if you know one, or accept the gap.")
        saved = st.session_state.get("saved_segments")
        default = [i for i in (saved if saved is not None else mapping.segment_ids()) if i in options]
        picked = st.multiselect(
            "Segments to use", list(options), default=default, key="segments_choice",
            format_func=lambda i: f"{options[i].name} · {options[i].provider}",
        )
        st.session_state["saved_segments"] = picked
        if run["allowed_providers"] is not None:
            st.caption("Only segments from " + ", ".join(run["allowed_providers"])
                       + " are offered, per brand guidelines.")
    if not picked:
        st.caption("Pick at least one audience segment to continue.")
    return bool(picked)


def screen_verify(run: dict[str, Any]) -> None:
    sub = st.session_state["submitted"]
    reconciled = run["reconciled"]
    step_indicator(2)
    st.subheader("Check what I understood")
    for warning in run["bundle"].warnings:
        st.warning(warning)
    n_need = sum(r.status in NEEDS_INPUT for r in reconciled.values())
    if n_need:
        noun = "item needs" if n_need == 1 else "items need"
        st.markdown(f"**{n_need} {noun} your call** before I can build the plan.")
    else:
        st.markdown("Everything is clear. Check it over, then create the plan.")
    with st.expander("Your request"):
        st.markdown(sub["chat_text"])
        if sub["pdf_name"]:
            st.caption(f"📎 {sub['pdf_name']}")

    choices = render_cards(reconciled, st.session_state["saved_choices"])
    st.session_state["saved_choices"] = choices
    resolved = resolve(reconciled, choices)
    audience_ready = render_audience(run, reconciled["target_audience"].value or [])
    render_publishers(run, reconciled["restricted_publishers"].value or [])
    tiers_ready = render_tiers(resolved, sum(f.amount for f in floors_for(active_commitments(run, resolved))))
    has_budget = resolved.values.get("budget_usd") is not None or bool(chosen_tiers(resolved))
    constraints = render_rules(run, resolved)

    back_col, create_col, _ = st.columns([1, 2, 2])
    back_col.button("← Back", key="back_to_input", on_click=go, args=("input",))
    create_col.button("Create media plan", type="primary", key="create_plan",
                      disabled=not resolved.ready or bool(constraints.blockers) or not audience_ready or not tiers_ready
                      or (resolved.ready and not has_budget),
                      on_click=go, args=("plan",))
    if not resolved.ready:
        st.caption("Waiting on: " + ", ".join(LABELS[f] for f in resolved.pending))
    elif not has_budget:
        st.caption("I still need a budget, or budget options, before I can plan. "
                   "Go back and add one to your request.")
    if constraints.blockers:
        st.caption("I can't plan until the problem above is resolved.")
    if st.session_state.get("debug"):
        st.divider()
        debug_panel(run)


def screen_plan(run: dict[str, Any]) -> None:
    resolved = resolve(run["reconciled"], st.session_state["saved_choices"])
    if not resolved.ready:  # choices were lost; send the user back to answer them
        st.session_state["phase"] = "verify"
        st.rerun()

    constraints = constraints_for(run, resolved, set(st.session_state.get("saved_overrides", set())))
    if constraints.blockers:  # a known hard conflict: never plan against it
        st.session_state["phase"] = "verify"
        st.rerun()

    step_indicator(3)
    st.subheader("Your draft media plan")
    tiers = chosen_tiers(resolved)
    scenarios = [(tier_label(t), t["budget_usd"]) for t in tiers] or [(None, resolved.values.get("budget_usd"))]
    plans: list[tuple[str | None, Any, str | None]] = []  # (label, plan, problem)
    for label, amount in scenarios:
        try:
            plan = build_dummy_plan({**resolved.values, "budget_usd": amount}, constraints=constraints,
                                    commitments=constraints.commitments)
            violations = validate_plan(plan, constraints)
        except PlanError as err:
            plans.append((label, None, str(err)))
            continue
        if violations:  # the validator is the last line of defense; this should never show
            plans.append((label, None, "I can't show this plan because it breaks a rule I know about: "
                          + " ".join(v.reason for v in violations)))
        else:
            plans.append((label, plan, None))

    shown = [p for _, p, _ in plans if p is not None]
    for label, _, problem in plans:
        if problem:
            st.warning(f"{label}: {problem}" if label else problem)
    if shown:
        for notice in constraints.warnings:
            st.warning(notice.text)
        st.markdown("**What I'm planning for**")
        with st.container(border=True):
            rows = summary_rows(resolved.values)
            if tiers:  # the tiers replace the single budget
                rows = [(l, "; ".join(t["label"] + ": $" + format(t["budget_usd"], ",.0f") for t in tiers)
                         if l == LABELS["budget_usd"] else txt)
                        for l, txt in rows if l != LABELS["budget_tiers"]]
            segments = chosen_segments(run)
            if segments:
                rows.append(("Audience segments", ", ".join(f"{s.name} ({s.provider})" for s in segments)))
            left_col, right_col = st.columns(2)
            for i, (label, text) in enumerate(rows):
                (left_col if i < (len(rows) + 1) // 2 else right_col).markdown(
                    f"**{label}**  \n{text.replace('; ', ', ')}"
                )

        gaps = run["mapping"].uncovered if run.get("mapping") is not None else ()
        if gaps:
            st.caption("Audience traits no catalog segment covers: " + "; ".join(u.trait for u in gaps) + ".")
        st.markdown("**Draft plan**" if len(shown) == 1 else "**Draft plans**")
        if len(shown) == 1:
            st.markdown(plan_table_markdown(shown[0]))
        else:
            for tab, (label, plan, _) in zip(st.tabs([l for l, p, _ in plans if p is not None]),
                                             [x for x in plans if x[1] is not None]):
                with tab:
                    st.markdown(plan_table_markdown(plan))
        if shown[0].excluded:
            st.caption("Left out because of your restrictions and brand guidelines: "
                       + ", ".join(shown[0].excluded) + ".")
        committed = [l for l in shown[0].lines if l.committed]
        if committed:
            st.caption("Existing commitments are minimums, not limits: "
                       + ", ".join(f"{l.publisher} gets at least ${l.committed:,.0f}" for l in committed)
                       + ". The rest of the budget is spread across all eligible publishers.")
        for name in shown[0].unplaced:
            st.warning(f"You have a commitment with {name}, but I don't have it in my catalog, "
                       "so I couldn't place it in the plan.")
        st.caption(
            "Illustrative draft: every number here is made up. The real plan will come from "
            "your inventory, pricing and an optimizer."
        )
        with st.expander("What the plan step received"):
            st.json({**resolved.to_dict(), "audience_segments": [s.id for s in chosen_segments(run)],
                     "planned_budgets": [a for _, a in scenarios]}, expanded=2)

    back_col, restart_col, _ = st.columns([1, 1, 2])
    back_col.button("← Back", key="back_to_verify", on_click=go, args=("verify",))
    restart_col.button("Start over", key="plan_start_over", on_click=reset_all)


def screen_rules() -> None:
    """Upload a prose rules document, compile it into structured rules, and review every rule
    before it is used. The model only proposes; nothing applies until you save."""
    st.subheader("Add rules from a document")
    st.markdown("Pick a brand-guidelines or agency-rules document. I'll propose structured rules, "
                "and nothing is used until you review each one and save.")
    loaded = {d.name: load_compile_case(d) for d in discover_compile_dirs()}
    # the Summit Ridge documents first: saved rules apply to the advertiser in your session
    samples = dict(sorted(loaded.items(), key=lambda kv: (not kv[0].startswith(("summit", "peak")), kv[0])))
    with st.container(border=True):
        choice = st.selectbox("Sample document", list(samples), key="rules_sample")
        sample = samples[choice]
        kind = sample.kind
        text = sample.text
        if mode == REAL:
            upload = st.file_uploader("Or upload your own (txt or PDF)", type=["txt", "pdf"], key="rules_upload")
            pasted = st.text_area("Or paste the text", key="rules_paste", height=120)
            kind = st.radio("What is it?", [BRAND, AGENCY], format_func=lambda k: KINDS[k], key="rules_kind")
            if upload is not None:
                if upload.name.lower().endswith(".pdf"):
                    from planner.ingest.pdf import pdf_to_text

                    tmp = Path(tempfile.mkdtemp()) / upload.name
                    tmp.write_bytes(upload.getvalue())
                    text = pdf_to_text(tmp).text
                else:
                    text = upload.getvalue().decode("utf-8", errors="replace")
            elif pasted.strip():
                text = pasted
        else:
            st.caption(f"{KINDS[kind].capitalize()} · demo mode replays a saved compile of this document.")
        with st.expander("The document"):
            st.text(text)
        if st.button("Compile rules", key="compile_rules", type="primary"):
            try:
                client = compile_client(choice) if mode == DEMO else AnthropicClient()
                st.session_state["compiled"] = compile_rules(text, kind, client)
                st.session_state["compile_n"] = st.session_state.get("compile_n", 0) + 1
                st.session_state["compile_source"] = choice
            except Exception as err:  # noqa: BLE001 - show it, let them retry
                st.session_state.pop("compiled", None)
                st.error(f"I couldn't compile that document ({type(err).__name__}): {err}")

    compiled = st.session_state.get("compiled")
    if compiled is not None:
        n = st.session_state.get("compile_n", 0)
        st.markdown(f"**Review the proposed rules** ({len(compiled.proposed)})")
        decisions: dict[str, Decision] = {}
        for p in compiled.proposed:
            r = p.rule
            with st.container(border=True):
                keep = st.checkbox(f"Keep: {r.type.replace('_', ' ')}"
                                   + (f" (§{r.section})" if r.section else ""),
                                   value=True, key=f"keep_{n}_{r.id}")
                left, right = st.columns([1, 3])
                strength = left.selectbox("Strength", ["hard", "soft"], index=["hard", "soft"].index(r.strength),
                                          key=f"strength_{n}_{r.id}")
                raw_values = right.text_input("Names (comma separated)", value=", ".join(r.values),
                                              key=f"values_{n}_{r.id}")
                st.caption(f"“{r.quote}”")
                for flag in p.flags:
                    st.warning(flag)
                if p.note:
                    st.info(p.note)
                values = tuple(v.strip() for v in raw_values.split(",") if v.strip())
                decisions[r.id] = Decision(accept=keep, strength=strength, values=values)
        if compiled.unsupported:
            with st.expander(f"Not captured ({len(compiled.unsupported)}): rules I can't express yet"):
                for u in compiled.unsupported:
                    st.markdown(f"- “{u.quote}”  \n  _{u.reason}_")
        if compiled.rejected:
            with st.expander(f"Proposals I rejected ({len(compiled.rejected)})"):
                for rej in compiled.rejected:
                    st.markdown(f"- {rej.reason}")
        if not compiled.proposed:
            st.info("I didn't find any rules I can use in this document.")

        applies_to = (advertiser["name"] if compiled.kind == BRAND
                      else f"the agency of {advertiser['name']}")
        st.caption(f"Saving applies these rules to {applies_to} for this session.")
        name = st.text_input("Name this document", value=st.session_state.get("compile_source", ""), key="rules_name")
        if st.button("Save reviewed rules", key="save_rules", type="primary", disabled=not compiled.proposed):
            try:
                rules = apply_review(compiled, decisions)
                if compiled.kind == BRAND:
                    adv_id = advertiser["advertiser_id"]
                    saved = dict(st.session_state.get("reviewed_guidelines", {}))
                    saved[adv_id] = to_guideline_set(rules, adv_id, name or "Uploaded guidelines", "reviewed",
                                                     compiled.document_text)
                    st.session_state["reviewed_guidelines"] = saved
                    target = advertiser["name"]
                else:
                    agency_id = advertiser.get("agency_id")
                    if not agency_id:
                        raise ValueError("this advertiser has no agency, so agency rules have nowhere to apply")
                    saved = dict(st.session_state.get("reviewed_agency", {}))
                    saved[agency_id] = to_agency_rule_set(rules, agency_id, name or "Uploaded rules", "reviewed")
                    st.session_state["reviewed_agency"] = saved
                    target = f"agency {agency_id}"
            except ValueError as err:
                st.error(str(err))
            else:
                st.session_state["rules_version"] = st.session_state.get("rules_version", 0) + 1
                st.session_state["rules_message"] = (
                    f"Saved {len(rules)} reviewed rule(s) for {target}. They apply to plans in this session.")
                st.session_state.pop("compiled", None)
                st.session_state["phase"] = "input"
                st.rerun()
    st.button("← Back", key="back_from_rules", on_click=go, args=("input",))


@st.cache_data(show_spinner=False)
def cached_free_eval(case_name: str):
    return free_eval(CASES[case_name])


def live_run_for(case: Case) -> dict[str, Any] | None:
    """The real model's run, when it was made on this case's own inputs (so its right answers apply)."""
    sub, run = st.session_state.get("submitted"), st.session_state.get("run")
    if sub is None or run is None or sub["mode"] != REAL or sub["case_name"] != case.name:
        return None
    return run if inputs_match_case(sub["chat_text"], sub["pdf_path"], case) else None


def render_evals() -> None:
    """The evals for the selected example case, collapsed so it never gets in the way.

    Demo mode: the code checks on the case's saved replies (free). The judge checks are listed as
    "not run", since a judge is a model. Real model mode: the same code checks on what the model
    just produced, and a button to run the judge checks on it (it calls your key)."""
    case = CASES.get(st.session_state["case_name"])
    with st.expander("Evals: how this case is graded"):
        if case is None:
            st.caption("Evals compare the result with known right answers, which only the example "
                       "cases have. Pick an example case to see its evals.")
            return
        live = live_run_for(case) if mode == REAL else None
        if live is not None:
            checks = live_eval(case, live["extraction"], live["mapping"], live["publisher_mapping"])
            if live["judged"] is not None:
                checks = with_judge_results(checks, live["judged"])
            if live["judge_error"]:
                st.warning(f"The judge could not run, so its checks are listed as not run: {live['judge_error']}")
            source = "Graded on what the real model just produced for this case."
        else:
            checks = cached_free_eval(case.name)
            if checks is None:
                st.caption("This case has no saved replies to grade for free. "
                           "Run `scripts/run_evals.py --live` to grade it with the real model.")
                return
            if mode == REAL:
                source = ("Graded on this case's saved replies. Build the plan on the case's own request in "
                          "this mode to grade the real model's output here, judge checks included.")
            elif REAL_AVAILABLE:
                source = ("Graded on this case's saved replies (free). Judge checks need a model: switch "
                          "to Real model and build the plan, and they run on the real output.")
            else:
                source = ("Graded on this case's saved replies (free). Judge checks need a model and "
                          "an API key, which this copy doesn't have.")
        st.markdown(f"**{case.name}**: {case.description}")
        st.caption(
            f"{source} They prove the code around the model; only a model run measures the model. "
            "They grade the example case as saved, not any edits you made to the request."
        )
        st.markdown(eval_summary(checks))
        st.caption(
            "**Graded by** says who decides pass or fail: plain code (exact match, rules, math) or a "
            "judge model (checks labeled `[judge]`). **Model involved** says whether a model "
            "produces the output being graded."
        )
        tab_tasks, tab_checks, tab_expected = st.tabs(["By task", "Every check", "What it expects"])
        with tab_tasks:
            st.dataframe(
                [{"Result": r.result, "Task": r.name, "Model involved": "yes" if r.uses_model else "no",
                  "Graded by": r.graded_by or "-", "Phase": r.phase}
                 for r in task_rows(checks)],
                hide_index=True, use_container_width=True, height=35 * (len(TASKS) + 1) + 3,
            )
        with tab_checks:
            rows = check_rows(checks)
            st.dataframe(rows, hide_index=True, use_container_width=True, height=min(35 * (len(rows) + 1) + 3, 420),
                         column_config={"Result": st.column_config.TextColumn(width="small")})
        with tab_expected:
            st.caption("The right answers this case is graded against.")
            st.json(expected_for_display(case), expanded=1)


def scroll_to_top_on_screen_change() -> None:
    """Streamlit keeps the scroll position across reruns; a new screen should start at the top."""
    if st.session_state.get("_shown_phase") != phase:
        st.session_state["_shown_phase"] = phase
        components.html(
            f"""<script>/* {time.time()} */
            const doc = window.parent.document;
            const main = doc.querySelector('[data-testid="stMain"]') || doc.querySelector('section.main');
            if (main) main.scrollTo({{top: 0, behavior: 'instant'}});
            </script>""",
            height=0,
        )


with root.container():
    scroll_to_top_on_screen_change()
    if phase == "input":
        screen_input()
    elif phase == "thinking":
        screen_thinking()
    elif phase == "rules":
        screen_rules()
    else:
        current_run = st.session_state.get("run")
        if current_run is None:  # e.g. the page was reloaded mid-flow
            st.session_state["phase"] = "input"
            st.rerun()
        elif phase == "verify":
            screen_verify(current_run)
        else:
            screen_plan(current_run)
    if phase in ("input", "verify", "plan"):
        render_evals()
