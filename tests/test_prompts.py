"""Prompt contracts: the research-backed date structure (docs/research.md §3a) and tag list (§3b)."""

from typing import get_args

import pytest

from app.db import load_personas
from app.models import Persona, SignalTag
from app.prompts import (
    DATE_TURNS, DIRECTOR_SCRIPT, EXCHANGE_TAGS, RECEIVER_TAGS, SIGNAL_TAGS, STAGES, stage_hint,
    twin_system_prompt,
)

CAST = {p["id"]: Persona(**p) for p in load_personas()}


# ---------------------------------------------------------------- stages

@pytest.mark.parametrize("turns, name", [
    ((1, 2), "Arrive"),
    ((3, 4), "The mix-up"),
    ((5,), "Recover and open up"),
    ((6,), "The rain"),
    ((7, 8, 9), "Go deeper"),
    ((10,), "Reflect"),
    ((11, 12), "Goodbye"),
])
def test_stage_plan_follows_the_research_arc(turns, name):
    for turn in turns:
        assert STAGES[turn].name == name


def test_every_turn_has_exactly_one_stage():
    assert sorted(STAGES) == list(range(1, DATE_TURNS + 1))


def test_hint_is_wrapped_and_offers_moves_as_options():
    hint = stage_hint(1)
    assert hint.startswith("<date_stage>Arrive:") and hint.endswith("</date_stage>")
    assert "only if they fit after reacting to your date" in hint
    assert "what are you having?" in hint


def test_the_mix_up_offers_no_script_so_the_reaction_stays_in_character():
    """The clash (Leo jokes, Zara snaps at the waiter) must come from the persona, not a move."""
    assert STAGES[3].moves == ()
    assert "under stress" in STAGES[3].aim


def test_friction_turns_match_the_director_script():
    assert {t: DIRECTOR_SCRIPT[t].kind for t in DIRECTOR_SCRIPT} == {3: "cafe_mixup", 6: "rainstorm"}
    assert STAGES[3].name == "The mix-up" and STAGES[6].name == "The rain"


def test_the_two_twins_never_get_the_same_move():
    all_moves = [move for stage in STAGES.values() for move in stage.moves]
    assert len(all_moves) == len(set(all_moves))


def test_each_twins_last_line_says_goodbye_without_plans():
    for turn in (DATE_TURNS - 1, DATE_TURNS):
        hint = stage_hint(turn)
        assert "last line" in hint and "without making plans to meet again" in hint
        assert "app" not in hint.lower().split()     # twins echo "the app" back


def test_reflection_stays_honest():
    """A twin that disliked the date must not be told to gush, or Leo's failure disappears."""
    assert "not flattering" in STAGES[10].aim


# ---------------------------------------------------------------- signal tags

def test_signal_tags_match_the_schema():
    assert list(SIGNAL_TAGS) == list(get_args(SignalTag))


def test_emitter_sets_only_name_known_tags():
    assert RECEIVER_TAGS <= set(SIGNAL_TAGS) and EXCHANGE_TAGS <= set(SIGNAL_TAGS)
    # DISCLOSED is about yourself; RUDE_TO_STAFF is observed about anyone at the table.
    assert not {"DISCLOSED", "RUDE_TO_STAFF", "REPAIR_ATTEMPT"} & (RECEIVER_TAGS | EXCHANGE_TAGS)


# ---------------------------------------------------------------- the system prompt

@pytest.fixture
def prompt():
    return twin_system_prompt(CAST["maya"], partner_name="Leo")


@pytest.mark.parametrize("rule", [
    "React to what your date just said first",           # responsiveness, follow-ups
    "At most one question per turn",                      # reciprocity over interrogation
    "Match how much your date opens up",                  # escalating, matched disclosure
    "If your date shares good news",                      # capitalization
    "you may try to lighten or fix it",                   # repair, judged by the receiver
    "never tag your own good behavior",                   # tag emitter rule (§3b)
    "what you privately noticed, even if you stayed polite out loud",
    "Your character always wins over the stage",
])
def test_prompt_carries_the_research_rules(prompt, rule):
    assert rule in prompt


def test_prompt_lists_every_tag_and_no_dropped_one(prompt):
    for tag in SIGNAL_TAGS:
        assert f"- {tag}:" in prompt
    assert "ANXIETY_SPIKE" not in prompt and "CURIOUS_QUESTION" not in prompt


def test_prompt_is_built_from_the_twin_not_the_paper(prompt):
    maya = CAST["maya"]
    assert maya.paper.headline not in prompt
    assert maya.twin.stress_response in prompt


def test_prompt_stays_compact(prompt):
    # Groq free tier: 8000 tokens/minute across two concurrent dates. The turn-12 prompt was
    # ~7.6k chars before the research pass and ~9.3k after; this keeps the system part in check.
    assert len(prompt) < 6500


@pytest.mark.parametrize("turn", [3, 4, 6])
def test_friction_turns_offer_no_moves(turn):
    """The first reaction to the waiter and the rain is the clash signal: persona only."""
    assert STAGES[turn].moves == ()
    assert "Ideas" not in stage_hint(turn)
