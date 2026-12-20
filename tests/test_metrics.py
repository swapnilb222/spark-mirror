"""Transcript metrics (docs/research.md §3c): pure code, robust to short or empty input."""

from app.metrics import (is_follow_up, lsm, reciprocity, repair_score, tokens,
                         transcript_metrics)
from app.models import TurnOutput


def turn(n, speaker, speech, tags=(), vibe=0.0):
    return {"turn": n, "speaker": speaker, "speech": speech,
            "private": TurnOutput(internal_thought="", speech=speech, signal_tags=list(tags),
                                  vibe_delta=vibe)}


def test_tokens_split_negation_contractions():
    assert tokens("I don't know") == ["i", "do", "n't", "know"]


def test_lsm_identical_text_is_one_and_different_styles_are_low():
    text = tokens("I think that we should go to the market and then maybe get some coffee, really.")
    assert lsm(text, text) > 0.99
    terse = tokens("Booked. Seven fifteen. Window table. Confirmed.")
    assert lsm(text, terse) < 0.3
    assert lsm([], text) == 0.0


def test_follow_up_needs_a_question_that_builds_on_the_partner():
    said = "I spent the weekend restoring an old bicycle."
    assert is_follow_up("Wait, which bicycle was it?", said)
    assert is_follow_up("Oh nice! How did you get into that?", said)
    assert not is_follow_up("Do you like movies?", said)
    assert not is_follow_up("Restoring bicycles sounds fun.", said)   # no question


def test_reciprocity_rewards_matched_deep_shares():
    assert reciprocity([3, 3])[0] > 0.99
    assert reciprocity([3, 0])[0] < 0.01
    assert reciprocity([0, 0, 0])[0] == 0.0          # nobody went deep
    assert reciprocity([0, 0, 1, 1, 1, 1, 1, 1, 3, 3])[1] > 0   # escalation (turns 9-16)
    assert reciprocity([0, 0, 1, 1, 1, 1, 3, 3])[1] == 0        # never got to go deeper


def test_repair_success_at_friction_turns():
    fixed = [turn(4, "b", "I'll get it remade.", ["REPAIR_ATTEMPT"], 0.3),
             turn(5, "a", "Thank you.", [], 0.5)]
    brushed = [turn(4, "b", "lol whatever", ["REPAIR_ATTEMPT"], 0.0),
               turn(5, "a", "Okay.", ["DISMISSED"], -0.5)]
    ignored = [turn(4, "b", "Anyway.", [], 0.0), turn(5, "a", "Sure.", [], 0.2)]
    assert repair_score(fixed, 3) == 1.0
    assert repair_score(brushed, 3) == 0.0
    assert repair_score(ignored, 3) == 0.0
    assert repair_score(fixed, 6) is None              # date never reached turn 7


def test_transcript_metrics_on_a_small_date():
    turns = [turn(1, "a", "I love bread. When I was a kid I baked with my gran, honestly."),
             turn(2, "b", "That's so lovely! What was that like?", ["FOLLOW_UP_QUESTION"]),
             turn(3, "a", "Warm. I still miss it, I feel.", ["DISCLOSED"]),
             turn(4, "b", "I remember my own gran too; I felt the same.", ["DISCLOSED", "REPAIR_ATTEMPT"], 0.4)]
    m = transcript_metrics(turns)
    assert m["followup_rate"] > 0 and m["appreciation"] >= 1
    assert m["reciprocity"] > 0 and m["repair"] == 1.0
    assert 0 <= m["lsm"] <= 1 and 0 <= m["balance"] <= 1


def test_transcript_metrics_never_crash_on_thin_input():
    for turns in ([], [turn(1, "a", "")], [turn(1, "a", "hi?"), turn(2, "b", "")],
                  [{"turn": 1, "speaker": "a", "speech": "hey",
                    "private": {"internal_thought": "", "speech": "hey"}}]):
        m = transcript_metrics(turns)
        assert all(isinstance(v, float) for v in m.values())
