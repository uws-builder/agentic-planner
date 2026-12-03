"""Audience traits no catalog segment covers: the mapper reports them as structured data, the
UI shows them, and code (and the judge) can check them. Planted faults prove the check can fail."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from planner.audiences import Uncovered, map_audience, mapping_output, parse_mapping
from planner.cases import CASES_DIR, load_case
from planner.checks import mapping_checks, run_case
from planner.demo import canned_mapping, demo_response, scripted_client
from planner.judge import mapping_material
from planner.model import ScriptedClient
from planner.schema import SchemaError
from planner.services import FakeAudienceCatalog

APP = str(Path(__file__).resolve().parent.parent / "src" / "planner" / "ui" / "streamlit_app.py")
CASE = "chat_uncovered_trait"
MERIDIAN = "Meridian Audience Data"
DESC = "Adults 25-44 who camp, hike and play pickleball"
BASE_IDS = ["mer_adults_25_34", "mer_adults_35_44", "mer_hikers_campers"]


@pytest.fixture(scope="module")
def catalog():
    return FakeAudienceCatalog().segments()


def reply(ids=BASE_IDS, uncovered=("plays pickleball",), rationale="r"):
    return {"mappings": [{"description": DESC, "segment_ids": list(ids), "rationale": rationale,
                          "uncovered_traits": list(uncovered)}]}


def mapped(response, catalog):
    return map_audience([DESC], catalog, [MERIDIAN], ScriptedClient([copy.deepcopy(response)]))


# ---- the output and its parsing ----------------------------------------------------------


def test_the_output_schema_requires_the_list_so_the_model_cannot_skip_it():
    item = mapping_output().json_schema["properties"]["mappings"]["items"]
    assert "uncovered_traits" in item["required"] and item["additionalProperties"] is False


def test_older_replies_without_the_field_still_parse():
    raw = {"mappings": [{"description": "d", "segment_ids": [], "rationale": "r"}]}
    assert parse_mapping(raw)[0]["description"] == "d"


@pytest.mark.parametrize("bad", ["pickleball", [1], [None], {"a": 1}])
def test_a_malformed_list_is_a_schema_error(bad):
    raw = {"mappings": [{"description": "d", "segment_ids": [], "rationale": "r", "uncovered_traits": bad}]}
    with pytest.raises(SchemaError):
        parse_mapping(raw)


def test_the_gaps_become_structured_data_on_the_mapping(catalog):
    m = mapped(reply(), catalog)
    assert m.uncovered == (Uncovered(DESC, "plays pickleball"),)
    assert m.segment_ids() == BASE_IDS


def test_empty_and_repeated_traits_are_cleaned_up(catalog):
    m = mapped(reply(uncovered=["plays pickleball", "  plays pickleball ", "", "  "]), catalog)
    assert [u.trait for u in m.uncovered] == ["plays pickleball"]


def test_no_gaps_means_an_empty_tuple(catalog):
    assert mapped(reply(uncovered=()), catalog).uncovered == ()


# ---- the code check: planted faults ---------------------------------------------------------


def checks(response, catalog):
    case = load_case(CASES_DIR / CASE)
    return {c.name: c for c in mapping_checks(case, mapped(response, catalog))}


def test_the_perfect_reply_passes_including_the_gap_check(catalog):
    result = checks(reply(), catalog)
    assert "reports the traits no segment covers" in result
    assert all(c.passed for c in result.values()), [c for c in result.values() if not c.passed]


def test_silently_dropping_the_trait_fails(catalog):
    result = checks(reply(uncovered=()), catalog)
    assert not result["reports the traits no segment covers"].passed
    assert "pickleball" in result["reports the traits no segment covers"].detail


def test_stretching_another_segment_over_the_trait_and_listing_nothing_fails(catalog):
    result = checks(reply(ids=BASE_IDS + ["mer_runners"], uncovered=()), catalog)
    assert not result["reports the traits no segment covers"].passed


def test_naming_the_wrong_gap_fails(catalog):
    result = checks(reply(uncovered=["racquet sports"]), catalog)
    assert not result["reports the traits no segment covers"].passed


def test_a_case_with_no_known_gap_gets_no_gap_check(catalog):
    case = load_case(CASES_DIR / "chat_only_complete")
    names = {c.name for c in mapping_checks(case, map_audience(
        ["Adults 25-44 who camp and hike"], catalog, [MERIDIAN],
        ScriptedClient([copy.deepcopy(canned_mapping("chat_only_complete"))])))}
    assert "reports the traits no segment covers" not in names


def test_the_whole_run_passes_on_the_gap_case():
    case = load_case(CASES_DIR / CASE)
    checks_ = run_case(case, scripted_client(CASE))
    assert all(c.passed for c in checks_), [c for c in checks_ if not c.passed]


# ---- the judge sees the structured list --------------------------------------------------------


def test_the_judge_is_shown_the_traits_the_mapper_says_are_uncovered():
    text = mapping_material([DESC], [], [{"description": DESC, "trait": "plays pickleball"}])
    assert "Traits the mapper says no chosen segment covers:" in text and "plays pickleball" in text
    assert "(none listed)" in mapping_material([DESC], [], [])


def test_judge_checks_pass_the_uncovered_list_to_the_judge():
    import re

    class Always:  # answers every criterion with a pass, and remembers what it was shown
        def __init__(self):
            self.calls = []

        def call_json(self, system, user, spec):
            self.calls.append(user)
            ids = re.findall(r"^- (\S+?):", user.split("## Criteria")[1], flags=re.M)
            return {"verdicts": [{"criterion": i, "passed": True, "reason": "ok"} for i in ids]}

    case = load_case(CASES_DIR / CASE)
    judge_client = Always()
    run_case(case, scripted_client(CASE), judge_client=judge_client)
    assert any("plays pickleball" in call for call in judge_client.calls)


# ---- the UI --------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    monkeypatch.setenv("PLANNER_DEMO_DELAY", "0")


def open_case(name: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    at.selectbox(key="case_name").select(name).run()
    at.button(key="build").click().run()
    assert not at.exception, at.exception
    return at


def warnings(at: AppTest) -> str:
    return "\n".join(w.value for w in at.warning)


def test_verify_warns_about_the_uncovered_trait():
    at = open_case(CASE)
    assert "Not covered by any catalog segment: plays pickleball" in warnings(at)


def test_the_plan_screen_repeats_the_gap_so_it_is_not_forgotten():
    at = open_case(CASE)
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    assert "Audience traits no catalog segment covers: plays pickleball." in "\n".join(c.value for c in at.caption)


def test_a_fully_covered_audience_shows_no_gap_warning():
    assert "Not covered by any catalog segment" not in warnings(open_case("chat_only_complete"))


def test_the_gap_does_not_block_planning():
    at = open_case(CASE)
    assert not at.button(key="create_plan").disabled  # a gap is a warning: the planner may accept it
