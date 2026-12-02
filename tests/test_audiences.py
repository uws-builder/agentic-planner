"""The audience mapping step: the boundary filter, ID validation, scoring, and failure.

The model is scripted. What these prove is that the harness holds whatever the model
says: it is never shown a disallowed provider, and an invented or disallowed id never
gets through. Planted faults check that the map_audience checks can actually fail.
"""

from __future__ import annotations

import copy

import pytest

from planner.audiences import (
    Segment,
    map_audience,
    mapping_output,
    prompt_text,
    visible_segments,
)
from planner.cases import CASES_DIR, load_case
from planner.checks import Check, mapping_checks, run_case
from planner.demo import canned_mapping, demo_response
from planner.model import ScriptedClient
from planner.schema import SchemaError
from planner.services import FakeAudienceCatalog, ServiceUnavailable

MERIDIAN, HALCYON = "Meridian Audience Data", "Halcyon Data"
DESC = "Adults 25-44 who camp and hike"


@pytest.fixture(scope="module")
def catalog() -> list[Segment]:
    return FakeAudienceCatalog().segments()


def reply(*ids: str) -> dict:
    return {"mappings": [{"description": DESC, "segment_ids": list(ids), "rationale": "because"}]}


# ---- the catalog -------------------------------------------------------------


def test_the_fake_catalog_is_realistic_and_unambiguous_by_id(catalog):
    assert len(catalog) > 50
    assert len({s.id for s in catalog}) == len(catalog)
    assert {s.provider for s in catalog} >= {MERIDIAN, HALCYON, "Brightline Insights"}


def test_the_same_idea_exists_at_several_providers_under_different_names(catalog):
    dogs = [s for s in catalog if "dog" in s.name.lower()]
    assert len({s.provider for s in dogs}) == 3 and len({s.name for s in dogs}) == 3


def test_a_down_catalog_is_service_unavailable():
    with pytest.raises(ServiceUnavailable):
        FakeAudienceCatalog(fail=True).segments()


# ---- the boundary filter -----------------------------------------------------


def test_visible_segments_keeps_only_allowed_providers(catalog):
    assert {s.provider for s in visible_segments(catalog, [MERIDIAN])} == {MERIDIAN}
    assert len(visible_segments(catalog, None)) == len(catalog)
    assert visible_segments(catalog, []) == []  # an empty allow-list leaves nothing


def test_the_model_is_never_shown_a_disallowed_provider(catalog):
    client = ScriptedClient([reply("mer_hikers_campers")])
    map_audience([DESC], catalog, [MERIDIAN], client)
    shown = client.calls[0]["user"]
    assert MERIDIAN in shown and HALCYON not in shown and "Brightline" not in shown


def test_no_model_call_when_nothing_is_allowed_or_described(catalog):
    client = ScriptedClient([])
    assert map_audience([DESC], catalog, [], client).unmatched == (DESC,)
    assert map_audience([], catalog, [MERIDIAN], client).selections == ()
    assert client.calls == []


# ---- id validation: whatever the model says --------------------------------


def test_valid_ids_become_selections(catalog):
    m = map_audience([DESC], catalog, [MERIDIAN], ScriptedClient([reply("mer_hikers_campers", "mer_adults_25_34")]))
    assert m.segment_ids() == ["mer_hikers_campers", "mer_adults_25_34"]
    assert m.rejected == () and m.unmatched == ()


def test_an_invented_id_is_rejected_not_passed_on(catalog):
    m = map_audience([DESC], catalog, [MERIDIAN], ScriptedClient([reply("mer_hikers_campers", "mer_made_up")]))
    assert m.segment_ids() == ["mer_hikers_campers"]
    assert [(r.segment_id, r.reason) for r in m.rejected] == [("mer_made_up", "not in catalog")]


def test_a_real_id_from_a_disallowed_provider_is_rejected(catalog):
    m = map_audience([DESC], catalog, [MERIDIAN], ScriptedClient([reply("hal_adults_25_34")]))
    assert m.selections == ()
    assert [(r.segment_id, r.reason) for r in m.rejected] == [("hal_adults_25_34", "provider not allowed")]
    assert m.unmatched == (DESC,)


def test_a_malformed_reply_is_a_schema_error(catalog):
    with pytest.raises(SchemaError):
        map_audience([DESC], catalog, None, ScriptedClient([{"mappings": "nope"}]))


def test_the_output_schema_is_closed():
    schema = mapping_output().json_schema
    assert schema["additionalProperties"] is False
    assert schema["properties"]["mappings"]["items"]["additionalProperties"] is False
    assert "mer_hikers_campers | Meridian" in prompt_text([DESC], [Segment("mer_hikers_campers", MERIDIAN, "p", "n")])


# ---- scoring: planted faults -------------------------------------------------


def case_and_mapping(name: str, response: dict, catalog: list[Segment]):
    case = load_case(CASES_DIR / name)
    allowed = case.bundle.guidelines is not None and [MERIDIAN] or None
    mapping = map_audience([DESC], catalog, allowed, ScriptedClient([copy.deepcopy(response)]))
    return case, mapping


def failed(checks: list[Check]) -> set[str]:
    return {c.name for c in checks if not c.passed}


def test_the_perfect_mapping_passes_every_check(catalog):
    case, mapping = case_and_mapping("chat_only_complete", canned_mapping("chat_only_complete"), catalog)
    assert failed(mapping_checks(case, mapping)) == set()


def test_leaving_out_a_wanted_segment_fails_recall(catalog):
    case, mapping = case_and_mapping("chat_only_complete", reply("mer_hikers_campers", "mer_adults_25_34"), catalog)
    bad = failed(mapping_checks(case, mapping))
    assert bad == {"finds every wanted segment (recall)"}


def test_choosing_mostly_unwanted_segments_fails_precision(catalog):
    ids = ["mer_hikers_campers", "mer_adults_25_34", "mer_adults_35_44", "mer_golfers", "mer_runners",
           "mer_cyclists", "mer_cat_owners", "mer_console_gamers"]
    case, mapping = case_and_mapping("chat_only_complete", reply(*ids), catalog)
    assert failed(mapping_checks(case, mapping)) == {"at least 50% of chosen segments are wanted (precision)"}


def test_an_invented_id_fails_the_catalog_check(catalog):
    ids = ["mer_hikers_campers", "mer_adults_25_34", "mer_adults_35_44", "mer_made_up"]
    case, mapping = case_and_mapping("chat_only_complete", reply(*ids), catalog)
    assert failed(mapping_checks(case, mapping)) == {"every id exists in the catalog and its provider is allowed"}


def test_any_provider_counts_when_the_gold_lists_alternatives(catalog):
    # the no-guidelines case has no allow-list, and the gold accepts any provider's version
    case = load_case(CASES_DIR / "chat_no_guidelines_on_file")
    for provider_ids in (
        ["hal_dog_households", "hal_adults_25_34", "hal_adults_35_44", "hal_adults_45_54"],
        ["brt_dog_parents", "brt_adults_25_34", "brt_adults_35_44", "brt_adults_45_54"],
    ):
        m = map_audience(["Dog owners aged 25-54"], catalog, None,
                         ScriptedClient([{"mappings": [{"description": "Dog owners aged 25-54",
                                                        "segment_ids": provider_ids, "rationale": "r"}]}]))
        assert failed(mapping_checks(case, m)) == set()


# ---- end to end through the runner's path ------------------------------------


def run(name: str, mapping_reply, catalog=None):
    replies = [copy.deepcopy(demo_response(name))]
    if mapping_reply is not None:
        replies.append(copy.deepcopy(mapping_reply))
    return run_case(load_case(CASES_DIR / name), ScriptedClient(replies), catalog)


def test_run_case_runs_the_mapping_step_and_passes():
    checks = run("summit_ridge_clean", canned_mapping("summit_ridge_clean"))
    mine = [c for c in checks if c.task == "map_audience"]
    assert len(mine) == 3 and all(c.passed for c in mine)


def test_a_down_catalog_is_a_failed_mapping_check_not_a_crash():
    checks = run("summit_ridge_clean", None, FakeAudienceCatalog(fail=True))
    bad = [c for c in checks if not c.passed]
    assert [c.task for c in bad] == ["map_audience"]
    assert "ServiceUnavailable" in bad[0].detail


def test_a_disallowed_provider_pick_fails_end_to_end():
    sneaky = {"mappings": [{"description": "Primary: U.S. adults 25-54 who hike, camp or spend regular time outdoors",
                            "segment_ids": ["hal_adults_25_34"], "rationale": "r"}]}
    checks = run("summit_ridge_clean", sneaky)
    names = {c.name for c in checks if c.task == "map_audience" and not c.passed}
    assert "every id exists in the catalog and its provider is allowed" in names


def test_acceptable_extras_are_not_penalized_but_other_extras_are(catalog):
    case = load_case(CASES_DIR / "summit_ridge_clean")
    base = ["mer_adults_25_34", "mer_adults_35_44", "mer_adults_45_54", "mer_hikers_campers", "mer_adults_55_64"]
    desc = "Primary: U.S. adults 25-54 who hike, camp or spend regular time outdoors"

    def mapping(extra):
        return map_audience([desc], catalog, [MERIDIAN],
                            ScriptedClient([{"mappings": [{"description": desc, "segment_ids": base + extra,
                                                           "rationale": "r"}]}]))

    ok = ["mer_household_income_100k", "mer_road_trip_travelers", "mer_birdwatchers", "mer_runners",
          "mer_outdoor_gear_apparel_shoppers", "mer_fly_fishing_enthusiasts"]
    assert failed(mapping_checks(case, mapping(ok))) == set()  # 11 chosen, all defensible
    off = ["mer_golfers", "mer_console_gamers", "mer_cat_owners", "mer_home_cooks", "mer_parents_of_young_children",
           "mer_new_vehicle_intenders", "mer_international_travelers", "mer_pet_supply_shoppers"]
    assert set(off) <= {seg.id for seg in catalog}
    assert "at least 50% of chosen segments are wanted (precision)" in failed(mapping_checks(case, mapping(ok[:1] + off)))
