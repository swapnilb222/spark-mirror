"""Evaluator: code decides the numbers, the LLM only votes and narrates. No network, no key."""

import asyncio

import pytest

from app.db import load_personas
from app.evaluator import (CHAMELEON_CAP, GOOD_DATE, MAX_STEP, START_CHEMISTRY, classify_clash, evaluate,
                           final_chemistry, running_chemistry, transcript_for, turn_step)
from app.models import Persona, TurnOutput


class ScriptedLLM:
    """Implements the LLM protocol from a dict of call_id -> reply (or exception to raise)."""

    def __init__(self, replies: dict | None = None):
        self.replies = replies or {}
        self.calls: list[dict] = []

    def _reply(self, call_id: str, **call):
        self.calls.append({"call_id": call_id, **call})
        reply = self.replies.get(call_id, RuntimeError(f"no scripted reply for {call_id}"))
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        return schema.model_validate(self._reply(call_id, system=system, messages=messages))

    async def complete_text(self, *, call_id, system, messages, **kwargs):
        return self._reply(call_id, system=system, messages=messages)


@pytest.fixture(scope="module")
def cast() -> dict[str, Persona]:
    return {p["id"]: Persona.model_validate(p) for p in load_personas()}


def out(tags=(), vibe=0.0, thought="hm") -> TurnOutput:
    return TurnOutput(internal_thought=thought, speech="...", signal_tags=list(tags), vibe_delta=vibe)


def date(a: str, b: str, outputs: list[TurnOutput]) -> list[dict]:
    """Alternating turns a, b, a, ... with a recognisable speech per turn."""
    return [{"turn": i + 1, "speaker": (a, b)[i % 2], "speech": f"line {i + 1}", "private": o}
            for i, o in enumerate(outputs)]


def run(coro):
    return asyncio.run(coro)


def yes_votes(prefix, *ids, yes=True):
    return {f"{prefix}/vote/{pid}": {"yes": yes, "reason": "felt right"} for pid in ids}


# ---------------------------------------------------------------- running chemistry

def test_running_chemistry_starts_at_fifty():
    assert running_chemistry([]) == START_CHEMISTRY


def test_tags_and_vibe_move_the_line():
    assert running_chemistry([out(["SHARED_LAUGH"], 0.5)]) == 50 + 4 + 4
    assert running_chemistry([out(["DISMISSED"], -0.5)]) == 50 - 6 - 4


def test_one_turn_never_jumps_more_than_max_step():
    huge = out(["SHARED_LAUGH", "FELT_UNDERSTOOD", "VALUES_ALIGN", "REPAIR_ATTEMPT"], 1.0)
    assert turn_step(huge) == MAX_STEP
    assert turn_step(out(["RUDE_TO_STAFF", "DISMISSED"], -1.0)) == -MAX_STEP


def test_chemistry_bends_towards_the_bounds_and_can_recover():
    awful = [out(["RUDE_TO_STAFF"], -1.0)] * 10
    low = running_chemistry(awful)
    assert 0 <= low < 5
    assert running_chemistry(awful + [out(["SHARED_LAUGH"], 0.5)]) > low

    great = [out(["FELT_UNDERSTOOD"], 1.0)] * 10
    assert 90 < running_chemistry(great) < 100       # close to the top, never flat at 100


def test_a_bad_moment_still_shows_on_a_great_date():
    great = [out(["FELT_UNDERSTOOD"], 1.0)] * 8
    peak = running_chemistry(great)
    assert peak - running_chemistry(great + [out(["DISMISSED"], -0.6)]) >= 8


def test_mirror_trap_beats_pacing_when_they_claimed_to_be_alike(cast):
    """The tag pattern of the recorded Maya-Leo date: more PACING_CLASH than DISMISSED."""
    pattern = [["PACING_CLASH", "DISMISSED"], ["VALUES_CLASH", "PACING_CLASH"],
               ["PACING_CLASH", "DISMISSED"], ["PACING_CLASH"], ["PACING_CLASH", "DISMISSED"], []]
    turns = date("maya", "leo", [out(tags, -0.3) for tags in pattern])
    assert classify_clash(cast["maya"], cast["leo"], turns, 16, mutual_yes=False) == "MIRROR_TRAP"


def test_high_chemistry_with_a_mutual_no_still_gets_a_label(cast):
    """Live: a Leo date scored 68 but both twins voted no; it must not read as 'no clash'."""
    turns = date("maya", "leo", [out(["VALUES_CLASH"], -0.2), out(["SHARED_LAUGH"], 0.4)] * 3)
    assert classify_clash(cast["maya"], cast["leo"], turns, 68, mutual_yes=False) == "MIRROR_TRAP"
    assert classify_clash(cast["maya"], cast["leo"], turns, 68, mutual_yes=True) is None


def test_mirroring_is_neutral_while_the_date_runs():
    assert running_chemistry([out(["MIRRORING"])] * 6) == START_CHEMISTRY


# ---------------------------------------------------------------- final chemistry + chameleon

def test_chameleon_is_capped_even_when_the_date_felt_great():
    turns = date("dev", "tess", [out(["FOLLOW_UP_QUESTION"], 0.6), out(["MIRRORING"], 0.8)] * 6)
    assert running_chemistry([t["private"] for t in turns]) > 80
    assert final_chemistry(turns) == CHAMELEON_CAP


def test_soft_chameleon_never_disagrees():
    # Tess mirrors on 2 of 6 turns and never shows a negative signal: still no real signal.
    tess = [out(["MIRRORING"], 0.5), out(["SHARED_LAUGH"], 0.5), out([], 0.4)] * 2
    dev = [out(["FOLLOW_UP_QUESTION"], 0.5)] * 6
    turns = date("dev", "tess", [x for pair in zip(dev, tess) for x in pair])
    assert final_chemistry(turns) <= CHAMELEON_CAP


def test_occasional_mirroring_with_real_opinions_is_not_a_chameleon(cast):
    pranav = [out(["MIRRORING"], 0.5), out(["REPAIR_ATTEMPT"], 0.6), out(["PACING_CLASH"], -0.2)] * 2
    maya = [out(["SHARED_LAUGH"], 0.5)] * 6
    turns = date("maya", "pranav", [x for pair in zip(maya, pranav) for x in pair])
    assert final_chemistry(turns) > CHAMELEON_CAP
    assert classify_clash(cast["maya"], cast["pranav"], turns, GOOD_DATE) is None


# ---------------------------------------------------------------- clash types

def test_emergent_dealbreaker_when_rudeness_meets_a_rudeness_dealbreaker(cast):
    turns = date("dev", "zara", [out(["SHARED_LAUGH"], 0.5), out(["RUDE_TO_STAFF"], -0.2)])
    assert classify_clash(cast["dev"], cast["zara"], turns, 70) == "EMERGENT_DEALBREAKER"


def test_rudeness_without_a_related_dealbreaker_is_not_a_dealbreaker(cast):
    turns = date("maya", "pranav", [out([], 0.5), out(["RUDE_TO_STAFF"], 0.5)])
    assert classify_clash(cast["maya"], cast["pranav"], turns, 70) is None


def test_chameleon_clash(cast):
    turns = date("dev", "tess", [out(["SHARED_LAUGH"], 0.5), out(["MIRRORING"], 0.5)] * 3)
    assert classify_clash(cast["dev"], cast["tess"], turns, 40) == "CHAMELEON"


def test_mirror_trap_when_alike_on_paper_but_dismissed_on_the_date(cast):
    turns = date("maya", "leo", [out(["DISMISSED"], -0.6), out(["SHARED_LAUGH"], 0.4)] * 3)
    assert classify_clash(cast["maya"], cast["leo"], turns, 31) == "MIRROR_TRAP"


def test_no_mirror_trap_when_they_never_claimed_to_be_alike(cast):
    # Maya and Pranav share no self-traits, so a bad date with them is not a *mirror* trap.
    turns = date("maya", "pranav", [out(["DISMISSED"], -0.6), out([], 0.0)] * 3)
    assert classify_clash(cast["maya"], cast["pranav"], turns, 31) is None


def test_pacing_mismatch_when_pacing_clashes_dominate(cast):
    turns = date("dev", "noor", [out(["PACING_CLASH"], -0.4), out(["DISMISSED"], -0.2),
                                 out(["PACING_CLASH"], -0.4)])
    assert classify_clash(cast["dev"], cast["noor"], turns, 35) == "PACING_MISMATCH"


def test_no_clash_on_a_good_date(cast):
    turns = date("maya", "pranav", [out(["REPAIR_ATTEMPT"], 0.7), out(["SHARED_LAUGH"], 0.6)] * 3)
    assert classify_clash(cast["maya"], cast["pranav"], turns, 85) is None


# ---------------------------------------------------------------- votes see only their own side

def test_vote_transcript_hides_the_partners_private_thoughts(cast):
    turns = date("maya", "leo", [out(thought="MAYA-SECRET"), out(thought="LEO-SECRET")])
    seen = transcript_for(cast["maya"], turns)
    assert "MAYA-SECRET" in seen and "LEO-SECRET" not in seen
    assert "<partner_utterance>line 2</partner_utterance>" in seen


# ---------------------------------------------------------------- full verdict

def leo_date() -> list[dict]:
    return date("maya", "leo", [
        out(["REPAIR_ATTEMPT"], 0.2), out(["SHARED_LAUGH"], 0.4),
        out(["DISMISSED", "BOUNDARY_HIT"], -0.8), out(["SHARED_LAUGH"], 0.3),
        out(["DISMISSED"], -0.7), out([], 0.1),
        out(["VALUES_CLASH"], -0.6), out(["SHARED_LAUGH"], 0.2),
    ])


def test_evaluate_mirror_trap_verdict(cast):
    llm = ScriptedLLM({
        "maya-leo/vote/maya": {"yes": False, "reason": "He laughed off every problem."},
        "maya-leo/vote/leo": {"yes": True, "reason": "She was fun!"},
        "maya-leo/verdict": "94% on paper, but it fell apart in person.",
    })
    verdict = run(evaluate(cast["maya"], cast["leo"], leo_date(), llm, "maya-leo"))
    assert verdict.paper_score == 94
    assert verdict.chemistry_score < 50
    assert verdict.clash_type == "MIRROR_TRAP"
    assert not verdict.intro_unlocked
    assert [v.yes for v in verdict.votes] == [False, True]
    assert verdict.summary == "94% on paper, but it fell apart in person."
    assert 2 <= len(verdict.evidence) <= 4
    # Strongest signals, shown in date order: the turn-3 dismissal must be among them.
    assert [e.turn for e in verdict.evidence] == [2, 3, 5, 7]
    assert "felt dismissed" in verdict.evidence[1].why
    assert [c["call_id"] for c in llm.calls] == ["maya-leo/vote/maya", "maya-leo/vote/leo",
                                                 "maya-leo/verdict"]


def test_evaluate_mutual_yes_unlocks_the_intro(cast):
    turns = date("maya", "pranav", [out(["REPAIR_ATTEMPT"], 0.7), out(["SHARED_LAUGH"], 0.6)] * 4)
    llm = ScriptedLLM({**yes_votes("mp", "maya", "pranav"), "mp/verdict": "A calm, kind match."})
    verdict = run(evaluate(cast["maya"], cast["pranav"], turns, llm, "mp"))
    assert verdict.intro_unlocked and verdict.clash_type is None
    # Placeholder speech carries no transcript metrics, so the composite sits below the signals.
    assert verdict.chemistry_score >= GOOD_DATE
    assert verdict.components["signals"] >= 80 and verdict.components["repair"] == 100
    assert set(verdict.metrics) >= {"lsm", "followup_rate", "reciprocity", "repair", "balance"}


def test_emergent_dealbreaker_blocks_the_intro_even_on_a_mutual_yes(cast):
    # Live, Dev's twin stayed polite and voted yes after Zara snapped at the waiter. Rudeness to
    # staff is Dev's own dealbreaker, so his human's hard no wins over his twin's politeness.
    turns = date("dev", "zara", [out(["SHARED_LAUGH"], 0.6), out(["RUDE_TO_STAFF"], 0.2)] * 4)
    llm = ScriptedLLM({**yes_votes("dz", "dev", "zara"), "dz/verdict": "Fun, until the waiter."})
    verdict = run(evaluate(cast["dev"], cast["zara"], turns, llm, "dz"))
    assert all(v.yes for v in verdict.votes)
    assert verdict.clash_type == "EMERGENT_DEALBREAKER" and not verdict.intro_unlocked


def test_evaluate_falls_back_when_every_llm_call_fails(cast):
    good = date("maya", "pranav", [out(["REPAIR_ATTEMPT"], 0.7), out(["SHARED_LAUGH"], 0.6)] * 4)
    verdict = run(evaluate(cast["maya"], cast["pranav"], good, ScriptedLLM(), "x"))
    assert all(v.yes for v in verdict.votes) and verdict.intro_unlocked
    assert "fell back" in verdict.votes[0].reason
    assert "Intro unlocked" in verdict.summary and "59% on paper" in verdict.summary

    bad = run(evaluate(cast["maya"], cast["leo"], leo_date(), ScriptedLLM(), "y"))
    assert not any(v.yes for v in bad.votes) and not bad.intro_unlocked
    assert "Mirror Trap" in bad.summary


def test_evaluate_accepts_private_as_plain_dicts(cast):
    turns = [{**t, "private": t["private"].model_dump()} for t in leo_date()]
    verdict = run(evaluate(cast["maya"], cast["leo"], turns, ScriptedLLM(), "z"))
    assert verdict.clash_type == "MIRROR_TRAP"


def test_evaluate_handles_an_empty_date(cast):
    verdict = run(evaluate(cast["maya"], cast["pranav"], [], ScriptedLLM(), "e"))
    assert verdict.chemistry_score == START_CHEMISTRY and verdict.evidence == []


def test_reciprocated_disclosure_earns_a_bonus():
    """§3f: DISCLOSED is +1, and +2 more when the partner's next turn discloses too."""
    alone = running_chemistry([out(["DISCLOSED"], 0.0), out([], 0.0)])
    matched = running_chemistry([out(["DISCLOSED"], 0.0), out(["DISCLOSED"], 0.0)])
    assert alone == 51 and matched == round(50 + 3 + 1 * (100 - 53) / 50, 1)


def test_summary_quoting_a_number_the_code_did_not_compute_falls_back(cast):
    # A recorded summary can outlive a scoring change; it must never show a stale percentage.
    turns = date("maya", "pranav", [out(["REPAIR_ATTEMPT"], 0.7), out(["SHARED_LAUGH"], 0.6)] * 4)
    llm = ScriptedLLM({**yes_votes("st", "maya", "pranav"),
                       "st/verdict": "Chemistry was a low 16%, despite 59% on paper."})
    verdict = run(evaluate(cast["maya"], cast["pranav"], turns, llm, "st"))
    assert "16%" not in verdict.summary and "59% on paper" in verdict.summary


def test_quotes_only_accepts_the_real_numbers():
    from app.evaluator import quotes_only
    assert quotes_only("94% on paper, 30% chemistry.", (94.0, 29.6))
    assert quotes_only("No numbers at all.", (94.0, 30.0))
    assert not quotes_only("A low 16%.", (94.0, 30.0))
