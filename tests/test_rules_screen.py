"""The rules review screen: compile a document, review each rule, save, and see the reviewed
rules change what the plan does. Demo mode replays a saved compile, so no API is used."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "src" / "planner" / "ui" / "streamlit_app.py")
OPEN_ROAD = "override_open road channels"


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")


def fresh() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def click(at: AppTest, key: str) -> AppTest:
    at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


def open_rules(sample: str = "summit_guidelines") -> AppTest:
    at = click(fresh(), "open_rules")
    at.selectbox(key="rules_sample").select(sample).run()
    return click(at, "compile_rules")


def text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption] + [w.value for w in at.warning]
    parts += [i.value for i in at.info] + [e.value for e in at.error] + [s.value for s in at.success]
    parts += [x.label for x in at.expander] + [s.value for s in at.subheader]
    return "\n".join(parts)


def keys(at: AppTest, prefix: str) -> list[str]:
    return sorted(w.key for w in [*at.checkbox, *at.selectbox, *at.text_input] if w.key and w.key.startswith(prefix))


def to_plan(at: AppTest) -> AppTest:
    click(at, "build")
    goal = at.radio(key="choice_goal_metric")
    goal.set_value(goal.options[0]).run()
    return click(at, "create_plan")


def tables(at: AppTest) -> list[str]:
    return [m.value for m in at.markdown if "| Publisher |" in m.value]


# ---- the screen --------------------------------------------------------------


def test_the_sidebar_opens_the_rules_screen_and_back_returns():
    at = click(fresh(), "open_rules")
    assert "Add rules from a document" in text(at)
    assert {"compile_rules", "back_from_rules"} <= {b.key for b in at.button}
    click(at, "back_from_rules")
    assert "Tell me what you need" in text(at)


def test_compiling_shows_every_proposed_rule_with_its_quote_and_strength():
    at = open_rules()
    assert "Review the proposed rules** (3)" in text(at)
    assert len(keys(at, "keep_")) == 3
    assert at.selectbox(key="strength_1_gr_2").value == "soft"  # 'Where possible, avoid'
    assert at.text_input(key="values_1_gr_1").value == "Vortex Stream, Hollow Peak Media, Dispatch Now News Network"
    assert "will not run on Vortex Stream" in text(at)


def test_statements_that_cannot_be_expressed_are_listed_not_lost():
    assert "Not captured (1)" in text(open_rules("summit_guidelines"))
    mixed = text(open_rules("mixed_signals"))
    assert "Not captured (2)" in mixed


def test_nothing_is_saved_until_the_save_button():
    at = open_rules()
    click(at, "back_from_rules")
    assert "Saved" not in text(at)
    assert "reviewed_guidelines" not in at.session_state


def test_the_save_button_is_disabled_when_nothing_was_proposed():
    from planner.compile import Compiled

    at = open_rules()
    at.session_state["compiled"] = Compiled("brand_guidelines", "text")
    at.run()
    assert at.button(key="save_rules").disabled
    assert "didn't find any rules" in text(at)


def test_a_compile_failure_is_shown_and_can_be_retried(monkeypatch):
    import planner.compile as compile_module

    def boom(*args, **kwargs):
        raise compile_module.SchemaError("bad reply")

    monkeypatch.setattr(compile_module, "compile_rules", boom)
    at = click(fresh(), "open_rules")
    click(at, "compile_rules")
    assert "couldn't compile that document" in text(at)


# ---- review changes what the plan does -------------------------------------------


def test_saving_returns_to_the_input_screen_with_a_confirmation():
    at = open_rules()
    click(at, "save_rules")
    assert "Tell me what you need" in text(at)
    assert "Saved 3 reviewed rule(s) for Summit Ridge Outdoors" in text(at)


def test_a_rule_rejected_in_review_is_not_applied_to_the_plan():
    at = open_rules()
    at.checkbox(key="keep_1_gr_2").uncheck().run()  # drop 'avoid Open Road Channels'
    click(at, "save_rules")
    click(at, "build")
    assert OPEN_ROAD not in {c.key for c in at.checkbox}  # no soft rule left to override
    goal = at.radio(key="choice_goal_metric")
    goal.set_value(goal.options[0]).run()
    click(at, "create_plan")
    assert "| Open Road Channels |" in tables(at)[0]  # nothing excludes it any more


def test_an_edit_in_review_is_what_is_applied():
    at = open_rules()
    at.selectbox(key="strength_1_gr_2").select("hard").run()  # a person hardens the soft rule
    click(at, "save_rules")
    click(at, "build")
    assert OPEN_ROAD not in {c.key for c in at.checkbox}  # hard rules are locked, not a choice
    goal = at.radio(key="choice_goal_metric")
    goal.set_value(goal.options[0]).run()
    click(at, "create_plan")
    assert "| Open Road Channels |" not in tables(at)[0]


def test_values_can_be_edited_in_review():
    at = open_rules()
    at.text_input(key="values_1_gr_2").set_value("Open Road Channels, Arena Live").run()
    click(at, "save_rules")
    at = to_plan(at)
    assert "| Arena Live |" not in tables(at)[0]


def test_without_reviewed_rules_the_fixtures_still_apply():
    at = to_plan(fresh())
    assert "| Open Road Channels |" not in tables(at)[0]  # the fixture's soft rule, left out by default


def test_start_over_forgets_reviewed_rules():
    at = open_rules()
    at.checkbox(key="keep_1_gr_2").uncheck().run()
    click(at, "save_rules")
    click(at, "start_over")
    at = to_plan(at)
    assert "| Open Road Channels |" not in tables(at)[0]  # back to the fixture


def test_reviewed_agency_rules_apply_to_the_advertisers_agency():
    at = open_rules("peak_agency_rules")
    click(at, "save_rules")
    assert "Saved 3 reviewed rule(s) for agency agy_peak_media" in text(at)
    at = to_plan(at)
    assert "| Arena Live |" not in tables(at)[0]


def test_a_saved_run_is_not_reused_after_the_rules_change():
    at = click(fresh(), "build")  # a run under the fixture rules
    click(at, "back_to_input")
    at = click(at, "open_rules")
    at.selectbox(key="rules_sample").select("summit_guidelines").run()
    click(at, "compile_rules")
    at.checkbox(key="keep_1_gr_2").uncheck().run()
    click(at, "save_rules")
    click(at, "build")
    assert OPEN_ROAD not in {c.key for c in at.checkbox}  # re-run under the reviewed rules, not reused
