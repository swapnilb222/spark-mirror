"""Matcher: the cast must produce the designed demo (paper pick fails, twin pick succeeds)."""

import sys
import types

import pytest

from app.db import load_personas
from app.matcher import (extract_features, overlap, paper_score, pick_dates, rank_matches,
                         twin_fit)
from app.models import HandshakeResult, MatchCandidate, Persona


def dealbreaker_handshake(a: Persona, b: Persona) -> HandshakeResult:
    """Stand-in for app.handshake: fails on the first self-reported fact either side rejects."""
    for asker, responder in ((a, b), (b, a)):
        for d in asker.dealbreakers:
            if responder.facts.get(d.fact) is d.rejects:
                return HandshakeResult(passed=False, exchanges=[], failed_on=d.label)
    return HandshakeResult(passed=True, exchanges=[])


@pytest.fixture(autouse=True)
def fake_handshake(monkeypatch):
    # The matcher imports app.handshake lazily, so a fake module keeps these tests independent.
    module = types.ModuleType("app.handshake")
    module.run_handshake = dealbreaker_handshake
    monkeypatch.setitem(sys.modules, "app.handshake", module)


def load_cast() -> dict[str, Persona]:
    return {p["id"]: Persona.model_validate(p) for p in load_personas()}


@pytest.fixture(scope="module")
def cast() -> dict[str, Persona]:
    return load_cast()


def ranked(cast, human_id):
    return {c.persona_id: c for c in rank_matches(cast[human_id], list(cast.values()))}


# ---------------------------------------------------------------- paper score

def test_overlap_is_symmetric_and_case_insensitive():
    assert overlap(["Travel", "music"], ["travel"]) == overlap(["travel"], ["travel", "MUSIC"])
    assert overlap([], ["x"]) == 0.0
    assert overlap(["a", "b"], ["a", "b"]) == 1.0


def test_paper_score_rewards_matching_self_descriptions_most(cast):
    # Leo and Pranav share the same values/interests overlap with Maya; only self-traits differ.
    assert paper_score(cast["maya"], cast["leo"]) == 94
    assert paper_score(cast["maya"], cast["pranav"]) == 59


def test_paper_score_is_symmetric(cast):
    assert paper_score(cast["dev"], cast["noor"]) == paper_score(cast["noor"], cast["dev"])


# ---------------------------------------------------------------- twin features and fit

def test_leo_is_not_mistaken_for_a_planner(cast):
    # "Plans are just suggestions" must not trigger the planner feature.
    leo = extract_features(cast["leo"])
    assert "plans_ahead" not in leo.flags
    assert {"avoids_structure", "laughs_off_problems"} <= leo.flags


def test_twin_fit_explains_every_point(cast):
    score, reasons = twin_fit(cast["maya"], cast["leo"])
    assert score == 50 + sum(int(r.split()[0]) for r in reasons)
    assert any("laughs them off" in r for r in reasons)


def test_twin_fit_rewards_needs_met_and_punishes_mirrors(cast):
    assert twin_fit(cast["dev"], cast["noor"])[0] > 80
    tess_score, tess_reasons = twin_fit(cast["dev"], cast["tess"])
    assert tess_score < 40
    assert any("mirrors" in r for r in tess_reasons)


def test_twin_score_is_clamped(cast):
    for a in cast.values():
        for b in cast.values():
            assert 0 <= twin_fit(a, b)[0] <= 100


# ---------------------------------------------------------------- ranking: Maya

def test_maya_pool_statuses(cast):
    c = ranked(cast, "maya")
    assert {k for k, v in c.items() if v.status == "eligible"} == {"leo", "pranav"}
    assert c["sam"].status == "blocked_handshake"
    assert c["sam"].reason == "Dealbreaker: Smoking"
    assert {k for k, v in c.items() if v.status == "filtered_preferences"} == {
        "zara", "noor", "tess", "clara"}


def test_maya_paper_picks_leo_twin_picks_pranav(cast):
    candidates = rank_matches(cast["maya"], list(cast.values()))
    assert pick_dates(candidates) == ("leo", "pranav")
    by_id = {c.persona_id: c for c in candidates}
    assert by_id["leo"].pick == "paper" and by_id["pranav"].pick == "twin"
    assert by_id["leo"].paper_score > by_id["pranav"].paper_score
    assert by_id["pranav"].twin_score > by_id["leo"].twin_score


def test_blocked_match_keeps_paper_score_but_has_no_twin_score(cast):
    sam = ranked(cast, "maya")["sam"]
    assert sam.paper_score > 80 and sam.twin_score is None


def test_ranking_is_paper_desc_with_filtered_last(cast):
    candidates = rank_matches(cast["maya"], list(cast.values()))
    scored = [c.paper_score for c in candidates if c.status != "filtered_preferences"]
    assert scored == sorted(scored, reverse=True)
    assert candidates[-1].status == "filtered_preferences"
    assert {"maya", "dev"}.isdisjoint(c.persona_id for c in candidates)   # only role "match"


# ---------------------------------------------------------------- ranking: Dev

def test_dev_pool_statuses(cast):
    c = ranked(cast, "dev")
    assert {k for k, v in c.items() if v.status == "eligible"} == {"zara", "noor", "tess", "clara"}
    assert {k for k, v in c.items() if v.status == "filtered_preferences"} == {"leo", "pranav", "sam"}


def test_dev_twin_picks_clara_and_tess_is_the_chameleon(cast):
    """The proof case: Clara's traits fit Dev's best (even above Noor's), yet their life plans
    pull apart, which only the date can show (Hidden Values Clash)."""
    c = ranked(cast, "dev")
    assert c["noor"].paper_score < c["zara"].paper_score
    assert c["clara"].paper_score < c["zara"].paper_score
    assert c["tess"].paper_score >= 75 and c["tess"].twin_score < 40
    top = max(v.twin_score for v in c.values() if v.twin_score is not None)
    assert c["clara"].twin_score == top and c["clara"].twin_score > c["noor"].twin_score


def test_clara_looks_complementary_to_dev_on_every_twin_rule(cast):
    score, reasons = twin_fit(cast["dev"], cast["clara"])
    assert score >= 90 and all(r.startswith("+") for r in reasons)
    assert any("Clara gives it" in r for r in reasons)          # reassurance, as Noor
    assert any("same conversational pace" in r for r in reasons)
    clara = extract_features(cast["clara"])
    assert {"offers_reassurance", "needs_reassurance", "curious"} <= clara.flags
    assert "plans_ahead" not in clara.flags                        # she never makes the plan


def tess_outscores_zara_on_paper() -> bool:
    people = load_cast()
    return paper_score(people["dev"], people["tess"]) >= paper_score(people["dev"], people["zara"])


@pytest.mark.xfail(tess_outscores_zara_on_paper(), strict=True,
                   reason="data: Tess's paper overlaps Dev's at least as much as Zara's on every "
                          "field; needs the Tess persona edit proposed to the lead")
def test_dev_paper_picks_zara(cast):
    assert pick_dates(rank_matches(cast["dev"], list(cast.values()))) == ("zara", "clara")


# ---------------------------------------------------------------- pick_dates edge cases

def candidate(pid, paper, twin, status="eligible"):
    return MatchCandidate(persona_id=pid, name=pid, paper_score=paper, twin_score=twin, status=status)


def test_twin_pick_excludes_the_paper_pick_even_if_it_fits_best():
    picks = pick_dates([candidate("a", 90, 95), candidate("b", 60, 70), candidate("c", 70, 40)])
    assert picks == ("a", "b")


def test_single_eligible_candidate_gets_both_picks():
    only = [candidate("a", 90, 20), candidate("x", 99, None, "blocked_handshake")]
    assert pick_dates(only) == ("a", "a")


def test_no_eligible_candidates_raises():
    with pytest.raises(ValueError):
        pick_dates([candidate("x", 99, None, "blocked_handshake")])


# ---------------------------------------------------------------- relationship goals

@pytest.mark.parametrize("a_goal,b_goal,ok", [
    ("long_term", "long_term", True), ("short_term", "short_term", True),
    ("long_term", "short_term", False), ("short_term", "long_term", False),
    ("open", "long_term", True), ("open", "short_term", True), ("open", "open", True),
])
def test_long_term_and_short_term_are_never_matched(cast, a_goal, b_goal, ok):
    from app.matcher import goals_compatible
    a = cast["dev"].model_copy(update={"relationship_goal": a_goal})
    b = cast["clara"].model_copy(update={"relationship_goal": b_goal})
    assert goals_compatible(a, b) is ok


def test_a_goal_mismatch_is_filtered_like_a_preference(cast):
    dev = cast["dev"].model_copy(update={"relationship_goal": "short_term"})
    c = {x.persona_id: x for x in rank_matches(dev, list(cast.values()))}
    assert c["clara"].status == "filtered_preferences"
    assert c["clara"].reason == "Looking for different things"


def test_goal_defaults_from_the_long_term_fact_and_keeps_it_in_step(cast):
    assert cast["maya"].relationship_goal == "long_term"
    open_minded = Persona(**{**cast["leo"].model_dump(), "relationship_goal": "open"})
    short = Persona(**{**cast["leo"].model_dump(), "relationship_goal": "short_term"})
    assert open_minded.facts["wants_long_term"] is True
    assert short.facts["wants_long_term"] is False


def test_the_twin_is_curious_about_different_things_for_each_goal():
    from app.prompts import twin_system_prompt
    raw = next(p for p in load_personas() if p["id"] == "maya")
    prompts = {goal: twin_system_prompt(Persona.model_validate({**raw, "relationship_goal": goal}),
                                        "Match A")
               for goal in ("long_term", "short_term", "open")}
    assert "next few years" in prompts["long_term"]
    assert "not after anything serious" in prompts["short_term"]
    assert "next few years" not in prompts["short_term"].split("Your goal:")[1][:400]
    assert "open to casual or long-term" in prompts["open"]
