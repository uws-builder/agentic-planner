"""Publisher mapping: the catalog, the deterministic matching (name, alias, parent), the
model path for the rest, and the safety properties.

The two properties that matter: mapping only WIDENS what is excluded (the names the planner
gave stay excluded whatever the mapping does), and every id the model returns is checked
against the catalog. Planted faults prove the checks can fail."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from planner.cases import CASES_DIR, load_case
from planner.checks import Check, publisher_checks, run_case
from planner.commitments import Commitment
from planner.demo import demo_response, scripted_client
from planner.model import ModelCallError, ScriptedClient
from planner.plan import CATALOG, build_dummy_plan
from planner.publishers import (
    Publisher,
    PublisherMapping,
    exclusion_names,
    map_publishers,
    match_exact,
    prompt_text,
)
from planner.rules import compose_constraints, validate_plan
from planner.schema import SchemaError
from planner.services import FakePublisherCatalog, ServiceUnavailable

APP = str(Path(__file__).resolve().parent.parent / "src" / "planner" / "ui" / "streamlit_app.py")
HOLLOW = {"pub_hollow_peak_media", "pub_hollow_peak_kids", "pub_hollow_peak_sports_network"}


@pytest.fixture(scope="module")
def catalog() -> list[Publisher]:
    return FakePublisherCatalog().publishers()


def reply(*pairs) -> dict:
    return {"mappings": [{"requested": n, "publisher_ids": list(ids), "rationale": "because"} for n, ids in pairs]}


def mapped(names, catalog, response=None):
    client = ScriptedClient([], by_output={"publisher_mapping": response or {"mappings": []}})
    return map_publishers(names, catalog, client), client


# ---- the catalog -------------------------------------------------------------


def test_the_catalog_is_consistent(catalog):
    ids = {p.id for p in catalog}
    assert len(ids) == len(catalog) > 30
    assert all(p.parent_id in ids for p in catalog if p.parent_id)
    assert {e.name for e in CATALOG} <= {p.name for p in catalog}  # everything the plan can buy is in it


def test_the_catalog_has_near_duplicate_names_on_purpose(catalog):
    names = {p.name for p in catalog}
    assert {"Vortex Stream", "Vortex Studios Network", "Open Road Channels", "Open Road Auto Network"} <= names


def test_a_down_catalog_is_service_unavailable():
    with pytest.raises(ServiceUnavailable):
        FakePublisherCatalog(fail=True).publishers()


# ---- deterministic matching --------------------------------------------------


@pytest.mark.parametrize("name,expected", [
    ("Dispatch Now News Network", {"pub_dispatch_now_news_network"}),
    ("  dispatch   now news network ", {"pub_dispatch_now_news_network"}),
    ("DNN", {"pub_dispatch_now_news_network"}),
    ("Open Road", {"pub_open_road_channels"}),  # the alias, not the similarly named auto network
    ("Vortex", {"pub_vortex_stream"}),  # not Vortex Studios Network
    ("Totally Unknown Network", set()),
])
def test_exact_and_alias_matching(catalog, name, expected):
    assert {p.id for p in match_exact(name, catalog)} == expected


def test_names_that_match_exactly_never_reach_the_model(catalog):
    m, client = mapped(["DNN", "Vortex Stream"], catalog)
    assert client.calls == []
    assert {p.id for p in m.entities()} == {"pub_dispatch_now_news_network", "pub_vortex_stream"}
    assert {r.how for r in m.resolutions} == {"exact"}


def test_a_parent_brings_its_properties(catalog):
    m, _ = mapped(["Hollow Peak Media"], catalog)
    assert set(m.entity_ids()) == HOLLOW
    res = m.resolutions[0]
    assert [p.id for p in res.publishers] == ["pub_hollow_peak_media"] and len(res.expanded) == 2


def test_a_parent_that_is_not_in_the_plan_still_excludes_its_plan_children(catalog):
    m, _ = mapped(["Northlight Media Group"], catalog)
    assert {"pub_northlight_streaming", "pub_northlight_studios"} <= set(m.entity_ids())


def test_a_child_does_not_bring_its_parent(catalog):
    m, _ = mapped(["Hollow Peak Kids"], catalog)
    assert m.entity_ids() == ["pub_hollow_peak_kids"]


# ---- the model path ----------------------------------------------------------


def test_only_the_leftover_names_go_to_the_model(catalog):
    m, client = mapped(["DNN", "Hollow Peak"], catalog, reply(("Hollow Peak", ["pub_hollow_peak_media"])))
    assert len(client.calls) == 1
    names_section = client.calls[0]["user"].split("## Catalog")[0]
    assert "Hollow Peak" in names_section and "DNN" not in names_section
    assert set(m.entity_ids()) == HOLLOW | {"pub_dispatch_now_news_network"}  # and the parent expanded


def test_a_parent_the_model_picks_also_brings_its_properties(catalog):
    m, _ = mapped(["Hollow Peak"], catalog, reply(("Hollow Peak", ["pub_hollow_peak_media"])))
    assert set(m.entity_ids()) == HOLLOW and m.resolutions[0].how == "model"


def test_an_invented_id_is_rejected_not_used(catalog):
    m, _ = mapped(["Hollow Peak"], catalog, reply(("Hollow Peak", ["pub_hollow_peak_media", "pub_made_up"])))
    assert [(r.publisher_id, r.reason) for r in m.rejected] == [("pub_made_up", "not in catalog")]
    assert "pub_made_up" not in m.entity_ids()


def test_a_name_the_model_cannot_place_is_unmatched(catalog):
    m, _ = mapped(["Zenith Premium Network"], catalog, reply(("Zenith Premium Network", [])))
    assert m.unmatched() == ["Zenith Premium Network"] and m.entities() == []


def test_the_model_cannot_map_a_name_that_was_not_asked_about(catalog):
    m, _ = mapped(["Hollow Peak"], catalog, reply(("Hollow Peak", ["pub_hollow_peak_media"]),
                                                  ("Vortex Stream", ["pub_vortex_stream"])))
    assert "pub_vortex_stream" not in m.entity_ids()


def test_a_malformed_reply_is_a_schema_error(catalog):
    with pytest.raises(SchemaError):
        mapped(["Hollow Peak"], catalog, {"mappings": "nope"})


def test_no_call_without_names_or_a_catalog():
    client = ScriptedClient([])
    assert map_publishers([], [Publisher("p", "P")], client).resolutions == ()
    assert map_publishers(["X"], [], client).unmatched() == ["X"]
    assert client.calls == []


def test_the_prompt_lists_the_names_and_the_catalog(catalog):
    text = prompt_text(["Hollow Peak"], catalog)
    assert "1. Hollow Peak" in text and "pub_hollow_peak_media | Hollow Peak Media" in text


# ---- safety: mapping only widens ---------------------------------------------


def test_the_names_as_given_are_always_kept():
    assert exclusion_names(["DNN", "Hollow Peak"], []) == ["DNN", "Hollow Peak"]  # a failed mapping: nothing lost
    entities = [Publisher("p1", "Dispatch Now News Network"), Publisher("p2", "dispatch now news network")]
    assert exclusion_names(["DNN"], entities) == ["DNN", "Dispatch Now News Network"]  # deduped by name


def test_a_failed_or_empty_mapping_never_removes_an_exclusion():
    given = ["Vortex Stream", "Hollow Peak Media"]
    with_mapping = compose_constraints(guidelines=None, user_exclusions=exclusion_names(given, [Publisher("p", "Arena Live")]))
    without = compose_constraints(guidelines=None, user_exclusions=exclusion_names(given, []))
    assert without.enforced_names() <= with_mapping.enforced_names()
    assert {"vortex stream", "hollow peak media"} <= without.enforced_names()


def test_an_alias_only_excludes_in_the_plan_through_the_mapping(catalog):
    m, _ = mapped(["DNN"], catalog)
    plain = build_dummy_plan({"budget_usd": 1_000_000, "restricted_publishers": ["DNN"]})
    assert "Dispatch Now News Network" in {l.publisher for l in plain.lines}  # the raw alias excludes nothing
    c = compose_constraints(guidelines=None, user_exclusions=exclusion_names(["DNN"], m.entities()))
    plan = build_dummy_plan({"budget_usd": 1_000_000}, constraints=c)
    assert "Dispatch Now News Network" not in {l.publisher for l in plan.lines}
    assert validate_plan(plan, c) == []


def test_excluding_a_parent_conflicts_with_a_commitment_with_its_property(catalog):
    m, _ = mapped(["Northlight Media Group"], catalog)
    cm = Commitment.from_dict({"id": "c", "publisher": "Northlight Streaming", "deal_type": "PG",
                               "remaining_usd": 50_000, "start": "2027-03-01", "end": "2027-08-22"})
    c = compose_constraints(guidelines=None, commitments=[cm],
                            user_exclusions=exclusion_names(["Northlight Media Group"], m.entities()))
    assert [n.code for n in c.blockers] == ["commitment_vs_hard_exclusion"]


# ---- checks: planted faults --------------------------------------------------


def checks_for_mapping(names, catalog, case_name, response=None) -> list[Check]:
    case = load_case(CASES_DIR / case_name)
    m, _ = mapped(names, catalog, response)
    return publisher_checks(case, m)


def failed(checks):
    return {c.name for c in checks if not c.passed}


def test_the_perfect_mapping_passes(catalog):
    checks = checks_for_mapping(["DNN", "Hollow Peak"], catalog, "chat_publisher_aliases",
                                reply(("Hollow Peak", ["pub_hollow_peak_media"])))
    assert failed(checks) == set()


def test_a_missed_property_fails(catalog):
    case = load_case(CASES_DIR / "chat_publisher_aliases")
    m, _ = mapped(["DNN", "Hollow Peak"], catalog, reply(("Hollow Peak", ["pub_hollow_peak_media"])))
    broken = PublisherMapping(tuple(
        type(r)(r.requested, r.publishers, (), r.how, r.rationale) for r in m.resolutions), m.rejected)  # no expansion
    bad = failed(publisher_checks(case, broken))
    assert bad == {"maps to exactly the expected entities (none missed, none extra)"}


def test_an_extra_entity_fails(catalog):
    checks = checks_for_mapping(["DNN", "Hollow Peak"], catalog, "chat_publisher_aliases",
                                reply(("Hollow Peak", ["pub_hollow_peak_media", "pub_vortex_stream"])))
    assert failed(checks) == {"maps to exactly the expected entities (none missed, none extra)"}


def test_an_invented_id_fails_the_catalog_check(catalog):
    checks = checks_for_mapping(["DNN", "Hollow Peak"], catalog, "chat_publisher_aliases",
                                reply(("Hollow Peak", ["pub_hollow_peak_media", "pub_made_up"])))
    assert failed(checks) == {"every id exists in the catalog"}


def test_the_whole_run_passes_and_a_model_failure_is_a_failed_check_not_a_crash():
    case = load_case(CASES_DIR / "chat_publisher_aliases")
    checks = run_case(case, scripted_client(case.name))
    assert all(c.passed for c in checks), [c for c in checks if not c.passed]

    class PublisherCallDown(ScriptedClient):
        def call_json(self, system, user, spec):
            if spec.name == "publisher_mapping":
                raise ModelCallError("down")
            return super().call_json(system, user, spec)

    base = scripted_client(case.name)
    client = PublisherCallDown(base.responses, by_output=base.by_output)
    bad = [c for c in run_case(case, client) if not c.passed]
    assert [c.task for c in bad] == ["map_publishers"] and "ModelCallError" in bad[0].detail


# ---- the UI ------------------------------------------------------------------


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


def page(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [w.value for w in at.warning] + [e.value for e in at.error]
    return "\n".join(parts)


def test_verify_shows_how_each_name_was_matched_with_the_entities_preselected():
    at = open_case("chat_publisher_aliases")
    text = page(at)
    assert "Publisher restrictions" in text
    assert "Matches by name or alias: Dispatch Now News Network." in text
    assert "Hollow Peak Media is the only catalog entry with that name" in text
    assert "It owns Hollow Peak Kids, Hollow Peak Sports Network" in text
    assert set(at.multiselect(key="publishers_choice").value) == HOLLOW | {"pub_dispatch_now_news_network"}


def test_the_confirmed_entities_become_locked_exclusions_and_the_names_given_stay():
    at = open_case("chat_publisher_aliases")
    text = page(at)
    assert "Hollow Peak Kids" in text and "DNN" in text  # both the mapped entity and the name as given


def test_the_choice_survives_going_back_and_forward_and_start_over_forgets_it():
    at = open_case("chat_publisher_aliases")
    at.multiselect(key="publishers_choice").set_value(["pub_dispatch_now_news_network"]).run()
    at.button(key="create_plan").click().run()
    assert not at.exception, at.exception
    at.button(key="back_to_verify").click().run()
    assert at.multiselect(key="publishers_choice").value == ["pub_dispatch_now_news_network"]
    at.button(key="start_over").click().run()
    at.button(key="build").click().run()
    assert set(at.multiselect(key="publishers_choice").value) == HOLLOW | {"pub_dispatch_now_news_network"}


def test_a_case_with_no_restrictions_shows_no_card():
    assert "Publisher restrictions" not in page(open_case("chat_two_goals"))


def test_an_outage_warns_keeps_the_given_names_and_planning_goes_ahead(monkeypatch):
    def down(self):
        raise ServiceUnavailable("publisher catalog is down")

    monkeypatch.setattr(FakePublisherCatalog, "publishers", down)
    at = open_case("chat_publisher_aliases")
    assert "couldn't check your restricted publishers against our catalog" in page(at)
    assert "publishers_choice" not in {m.key for m in at.multiselect}
    assert not at.button(key="create_plan").disabled
