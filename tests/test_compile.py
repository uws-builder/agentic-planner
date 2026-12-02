"""Compiling prose rules: the model proposes, code validates and cross-checks, a person
reviews. Planted faults prove each check can fail, and the headline test shows the compiled
and reviewed rules equal the hand-written fixtures the rest of the system already uses."""

from __future__ import annotations

import copy
import json

import pytest

from planner.cases import COMPILE_CASES_DIR, discover_compile_dirs, load_compile_case
from planner.checks import Check, compile_checks, run_compile_case
from planner.compile import (
    AGENCY,
    BRAND,
    Decision,
    apply_review,
    compile_output,
    compile_rules,
    to_agency_rule_set,
    to_guideline_set,
    wording_flags,
)
from planner.demo import compile_client
from planner.model import ModelCallError, ScriptedClient
from planner.rules import compose_constraints
from planner.schema import SchemaError
from planner.services import FakeAgencyRules, FakeGuidelines

NAMES = [d.name for d in discover_compile_dirs()]
DOC = "We will not run on Alpha Net. Please avoid Beta TV where possible. Approved: Orion Audiences only."


def rule(type="publisher_exclusion", strength="hard", values=("Alpha Net",), quote="We will not run on Alpha Net.",
         section="1", note=""):
    return {"type": type, "strength": strength, "values": list(values), "quote": quote, "section": section, "note": note}


def run(rules, unsupported=(), text=DOC, kind=BRAND):
    client = ScriptedClient([], by_output={"rule_compilation": {"rules": list(rules), "unsupported": list(unsupported)}})
    return compile_rules(text, kind, client)


def case(name):
    return load_compile_case(COMPILE_CASES_DIR / name)


# ---- validation: code does not trust the model --------------------------------


def test_a_valid_proposal_becomes_a_rule_with_a_code_assigned_id():
    c = run([rule(), rule(strength="soft", values=("Beta TV",), quote="Please avoid Beta TV where possible.")])
    assert [p.rule.id for p in c.proposed] == ["gr_1", "gr_2"]
    assert c.proposed[0].rule.values == ("Alpha Net",) and c.rejected == ()


def test_agency_rules_get_their_own_id_prefix():
    assert run([rule()], kind=AGENCY).proposed[0].rule.id == "ar_1"


@pytest.mark.parametrize("bad,reason", [
    (rule(quote="We will never run on Alpha Net, ever."), "quote not found in the document"),
    (rule(values=("Zeta Network",)), "'Zeta Network' does not appear in the document"),
    ({**rule(), "type": "brand_safety"}, "unknown rule type"),
    ({**rule(), "strength": "medium"}, "unknown strength"),
    (rule(values=()), "values must be a non-empty list"),
    (rule(quote=""), "no quote"),
])
def test_a_bad_proposal_is_rejected_with_a_reason_and_never_becomes_a_rule(bad, reason):
    c = run([bad])
    assert c.proposed == () and reason in c.rejected[0].reason


def test_the_same_rule_twice_is_one_rule():
    assert len(run([rule(), rule()]).proposed) == 1


def test_the_quote_check_ignores_case_spacing_and_curly_quotes():
    text = "We won’t run   on\nAlpha Net."
    c = run([rule(quote="we won't run on alpha net.")], text=text)
    assert len(c.proposed) == 1


def test_an_unsupported_statement_must_really_be_in_the_document():
    c = run([rule()], unsupported=[{"quote": "We will not run on Alpha Net.", "reason": "x"},
                                   {"quote": "Brand safety: nothing above PG-13.", "reason": "invented"}])
    assert [u.quote for u in c.unsupported] == ["We will not run on Alpha Net."]  # the invented one is dropped


def test_bad_input_and_malformed_replies_are_errors():
    with pytest.raises(ValueError):
        run([rule()], text="   ")
    with pytest.raises(ValueError):
        run([rule()], kind="other")
    client = ScriptedClient([], by_output={"rule_compilation": {"rules": "nope", "unsupported": []}})
    with pytest.raises(SchemaError):
        compile_rules(DOC, BRAND, client)


def test_the_output_schema_is_closed_and_small():
    schema = compile_output().json_schema
    assert schema["additionalProperties"] is False
    assert schema["properties"]["rules"]["items"]["additionalProperties"] is False
    assert len(json.dumps(schema)) < 2500  # the API rejects schemas that are too large


# ---- the wording cross-check -------------------------------------------------


@pytest.mark.parametrize("strength,quote,flagged", [
    ("hard", "Please avoid Beta TV where possible.", True),
    ("soft", "We will not run on Alpha Net.", True),
    ("soft", "Please avoid Beta TV where possible.", False),
    ("hard", "We will not run on Alpha Net.", False),
    ("hard", "Third-party data must come from Orion only, ideally.", True),  # mixed wording
])
def test_the_wording_cross_check_flags_disagreements(strength, quote, flagged):
    assert bool(wording_flags(strength, quote)) is flagged


def test_a_flag_reaches_the_reviewer():
    c = run([rule(strength="hard", values=("Beta TV",), quote="Please avoid Beta TV where possible.")])
    assert "preference" in c.proposed[0].flags[0]


# ---- the review: nothing is applied unreviewed ---------------------------------


def two_rules():
    return run([rule(), rule(strength="soft", values=("Beta TV",), quote="Please avoid Beta TV where possible.")])


def test_every_proposed_rule_needs_a_decision():
    c = two_rules()
    with pytest.raises(ValueError, match="not reviewed yet: gr_2"):
        apply_review(c, {"gr_1": Decision()})


def test_accepting_rejecting_and_editing():
    c = two_rules()
    rules = apply_review(c, {"gr_1": Decision(), "gr_2": Decision(accept=False)})
    assert [r.id for r in rules] == ["gr_1"]
    edited = apply_review(c, {"gr_1": Decision(strength="soft", values=("Alpha Net", "Alpha Kids")),
                              "gr_2": Decision()})
    assert edited[0].strength == "soft" and edited[0].values == ("Alpha Net", "Alpha Kids")
    assert edited[0].quote == c.proposed[0].rule.quote  # the evidence stays as the document said it


@pytest.mark.parametrize("bad", [Decision(strength="medium"), Decision(values=()), Decision(values=("  ",))])
def test_an_invalid_edit_is_refused(bad):
    with pytest.raises(ValueError):
        apply_review(two_rules(), {"gr_1": bad, "gr_2": Decision()})


def test_a_rejected_rule_has_no_effect_on_the_plan_rules():
    c = two_rules()
    rules = apply_review(c, {"gr_1": Decision(accept=False), "gr_2": Decision()})
    gs = to_guideline_set(rules, "adv_x", "Doc", "1", DOC)
    names = {e.publisher for e in compose_constraints(guidelines=gs).exclusions}
    assert names == {"Beta TV"}


# ---- the headline: reviewed compiled rules equal the fixtures ------------------


def same_rules(compiled, fixture) -> bool:
    """Equal in everything but the quote: a hand-written fixture may quote a shorter clause than
    the model did, and compile validation already proves each quote is in the document."""
    key = lambda r: (r.id, r.type, r.strength, r.values, r.section)  # noqa: E731
    return [key(r) for r in compiled] == [key(r) for r in fixture]


def test_compiled_and_reviewed_summit_guidelines_equal_the_fixture_rules():
    c = case("summit_guidelines")
    compiled = compile_rules(c.text, c.kind, compile_client(c.name))
    rules = apply_review(compiled, {p.rule.id: Decision() for p in compiled.proposed})
    assert same_rules(rules, FakeGuidelines().get("adv_summit_ridge").rules)


def test_compiled_and_reviewed_agency_rules_equal_the_fixture_rules():
    c = case("peak_agency_rules")
    compiled = compile_rules(c.text, c.kind, compile_client(c.name))
    rules = apply_review(compiled, {p.rule.id: Decision() for p in compiled.proposed})
    assert same_rules(rules, FakeAgencyRules().get("agy_peak_media").rules)
    assert to_agency_rule_set(rules, "agy_peak_media", "n", "1").rules_of("publisher_exclusion", "hard")[0].values == ("Arena Live",)


# ---- the eval checks: planted faults ------------------------------------------


def checks(name, mutate=lambda raw: raw):
    c = case(name)
    raw = mutate(copy.deepcopy(json.loads((COMPILE_CASES_DIR / name / "canned.json").read_text())))
    client = ScriptedClient([], by_output={"rule_compilation": raw})
    return compile_checks(c, compile_rules(c.text, c.kind, client))


def failed(cs: list[Check]) -> set[str]:
    return {c.name for c in cs if not c.passed}


@pytest.mark.parametrize("name", NAMES)
def test_the_perfect_compilation_passes_every_check(name):
    assert failed(checks(name)) == set()


def test_a_missed_rule_fails():
    bad = failed(checks("summit_guidelines", lambda r: r.update(rules=r["rules"][:2]) or r))
    assert bad == {"finds every expected rule"}


def test_the_decoy_partner_turned_into_an_exclusion_is_an_invented_rule():
    def decoy(raw):
        raw["rules"].append({"type": "publisher_exclusion", "strength": "hard", "values": ["Delta Streaming"],
                             "quote": "Delta Streaming is one of our retail partners", "section": "1.3", "note": ""})
        return raw

    assert failed(checks("mixed_signals", decoy)) == {"invents no rule"}


def test_a_preference_read_as_hard_fails_classification():
    def flip(raw):
        raw["rules"][1]["strength"] = "hard"  # 'try to stay away from Beta TV' is soft
        return raw

    assert failed(checks("mixed_signals", flip)) == {"hard vs soft classified correctly"}


def test_a_fabricated_quote_fails_the_validity_check():
    def fake(raw):
        raw["rules"][0]["quote"] = "a sentence the document never contains"
        return raw

    assert "every proposal is valid (verbatim quote, names in the document)" in failed(checks("mixed_signals", fake))


def test_dropping_the_unsupported_statements_fails():
    bad = failed(checks("mixed_signals", lambda r: r.update(unsupported=[]) or r))
    assert bad == {"statements it cannot express are surfaced, not lost"}


def test_an_ambiguous_rule_may_be_read_either_way_only_if_flagged():
    def soft(note):
        def f(raw):
            raw["rules"][2]["strength"] = "soft"
            raw["rules"][2]["note"] = note
            return raw
        return f

    assert failed(checks("peak_agency_rules", soft("Sign-off exception: please confirm."))) == set()
    assert failed(checks("peak_agency_rules", soft(""))) == {"hard vs soft classified correctly"}


def test_a_model_failure_is_a_failed_check_not_a_crash():
    class Down(ScriptedClient):
        def call_json(self, system, user, spec):
            raise ModelCallError("down")

    bad = run_compile_case(case("mixed_signals"), Down([]))
    assert [c.passed for c in bad] == [False] and "ModelCallError" in bad[0].detail
