"""Date engine tests: a scripted fake LLM and a fake evaluator, no network, no key."""

import asyncio
import sys
import types

import pytest

from app.db import load_personas
from app.llm import LLMUnavailableError
from app.models import Persona, TurnOutput, Verdict, Vote
from app.orchestrator import DateSpec, run_date, run_dates_concurrently
from app.prompts import RELAYS, chip_for_answer, chip_for_persona

CAST = {p["id"]: Persona(**p) for p in load_personas()}


class FakeLLM:
    """Answers every turn with a TurnOutput derived from the call id, and records each call."""

    def __init__(self, speech_for=None, fail_on: str | None = None):
        self.calls: list[dict] = []
        self.speech_for = speech_for or (lambda call_id: f"line for {call_id}")
        self.fail_on = fail_on

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        self.calls.append({"call_id": call_id, "system": system, "messages": messages})
        if self.fail_on and self.fail_on in call_id:
            raise LLMUnavailableError("rate limited for 3600s")
        speaker = call_id.rsplit("/", 1)[-1]
        return schema(internal_thought=f"SECRET thought of {speaker} at {call_id}",
                      speech=self.speech_for(call_id), signal_tags=["CURIOUS_QUESTION"],
                      vibe_delta=0.1)

    async def complete_text(self, *, call_id, system, messages, **kwargs):
        return "text"


@pytest.fixture
def evaluator(monkeypatch):
    """A stand-in evaluator module, so these tests don't depend on scoring logic."""
    fake = types.ModuleType("app.evaluator")
    fake.prefixes = []                       # call_prefix of every evaluate() call
    fake.running_chemistry = lambda outputs: 50.0 + len(outputs)

    async def evaluate(a, b, turns, llm, call_prefix):
        fake.prefixes.append(call_prefix)
        votes = [Vote(persona_id=p.id, yes=True, reason="ok") for p in (a, b)]
        return Verdict(paper_score=90, chemistry_score=70, clash_type=None, summary="fine",
                       evidence=[], votes=votes, intro_unlocked=True)

    fake.evaluate = evaluate
    monkeypatch.setitem(sys.modules, "app.evaluator", fake)
    return fake


def answering(answer: str, source: str = "human"):
    async def ask_human(date_id, question, chips, timeout_s):
        return answer, source
    return ask_human


def date(a: str, b: str, llm, ask_human=None, **kwargs):
    """Run one date; return (verdict, events)."""
    events = []

    async def emit(event):
        events.append(event)

    verdict = asyncio.run(run_date(f"{a}-{b}", CAST[a], CAST[b], llm, emit,
                                   ask_human or answering("Laugh it off"), **kwargs))
    return verdict, events


def types_of(events):
    return [e.type for e in events]


# ---------------------------------------------------------------- the full flow

def test_full_date_emits_events_in_order(evaluator):
    verdict, events = date("maya", "leo", FakeLLM())
    kinds = types_of(events)

    assert verdict.intro_unlocked
    assert kinds[:2] == ["status", "handshake"]
    assert kinds.count("turn") == 12
    assert [e.payload["kind"] for e in events if e.type == "director"] == ["cafe_mixup", "rainstorm"]
    # The relay pauses before turn 3 is spoken, and the date resumes after the answer.
    pause, resume = kinds.index("pause"), kinds.index("resume")
    first_turn_3 = next(i for i, e in enumerate(events) if e.type == "turn" and e.payload["turn"] == 3)
    assert kinds.index("director") < pause < resume < first_turn_3
    assert kinds[-4:] == ["vote", "vote", "verdict", "status"]
    assert events[-1].payload["state"] == "done"


def test_turns_alternate_with_the_demo_human_opening(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    speakers = [e.payload["speaker"] for e in events if e.type == "turn"]
    assert speakers == ["maya", "leo"] * 6


def test_turn_payload_matches_the_contract(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    turn = next(e for e in events if e.type == "turn")
    assert set(turn.payload) == {"turn", "speaker", "speaker_name", "speech", "private", "chemistry"}
    assert turn.payload["chemistry"] == 51.0
    TurnOutput.model_validate(turn.payload["private"])


def test_status_carries_partner_and_paper_score(evaluator):
    _, events = date("maya", "leo", FakeLLM(), paper_score=94.0)
    assert events[0].payload == {"state": "running", "paper_score": 94.0,
                                 "partner": {"id": "leo", "name": "Leo", "city": "Melbourne"}}


# ---------------------------------------------------------------- relay and branching

def test_call_ids_carry_the_branch_after_the_relay(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm, answering("Laugh it off"))
    ids = [c["call_id"] for c in llm.calls]
    assert ids[:3] == ["maya-leo/turn-01/maya", "maya-leo/turn-02/leo", "maya-leo/b1/turn-03/maya"]
    assert ids[-1] == "maya-leo/b1/turn-12/leo"
    assert evaluator.prefixes == ["maya-leo/b1"]
    assert not any("#" in i for i in ids)


def test_free_text_answer_maps_to_a_chip_and_reaches_only_the_asking_twin(evaluator):
    llm = FakeLLM()
    _, events = date("maya", "leo", llm, answering("honestly I'd just send it back"))
    resume = next(e for e in events if e.type == "resume")
    assert resume.payload == {"turn": 3, "answer": "honestly I'd just send it back",
                              "source": "human", "chip": 0}
    maya_turn_3 = next(c for c in llm.calls if c["call_id"].endswith("turn-03/maya"))
    assert "send it back" in maya_turn_3["messages"][-1]["content"]
    leo_prompts = str([c["messages"] for c in llm.calls if c["call_id"].endswith("/leo")])
    assert "send it back" not in leo_prompts and "private_note" not in leo_prompts


def test_timeout_falls_back_to_the_twins_own_stress_response(evaluator):
    llm = FakeLLM()
    _, events = date("maya", "leo", llm, answering("", "timeout"))
    resume = next(e for e in events if e.type == "resume")
    # Maya's twin "needs a plan" -> she would ask them to fix it.
    assert resume.payload == {"turn": 3, "answer": "Ask them to fix it, politely",
                              "source": "timeout", "chip": 0}
    assert "private_note" not in str(llm.calls[2]["messages"])


def test_a_relay_that_raises_is_treated_as_a_timeout(evaluator):
    async def broken(*args):
        raise RuntimeError("socket closed")
    verdict, events = date("maya", "leo", FakeLLM(), broken)
    assert verdict is not None
    assert next(e for e in events if e.type == "resume").payload["source"] == "timeout"


def test_status_goes_awaiting_human_during_the_pause(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    states = [e.payload["state"] for e in events if e.type == "status"]
    assert states == ["running", "awaiting_human", "running", "done"]


# ---------------------------------------------------------------- isolation and guardrails

def test_twins_never_see_each_others_thoughts_or_profile(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    for call in llm.calls:
        speaker = call["call_id"].rsplit("/", 1)[-1]
        partner = "leo" if speaker == "maya" else "maya"
        seen = call["system"] + str(call["messages"])
        assert f"SECRET thought of {partner}" not in seen
        assert CAST[speaker].paper.headline not in call["system"]
    leo_turn_2 = llm.calls[1]["messages"][-1]["content"]
    assert "<partner_utterance>line for maya-leo/turn-01/maya</partner_utterance>" in leo_turn_2


def test_both_twins_hear_the_director_scenes(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    maya_3 = llm.calls[2]["messages"][-1]["content"]
    leo_4 = llm.calls[3]["messages"][-1]["content"]
    assert "wrong order" in maya_3 and "wrong order" in leo_4


def test_guardrail_redacts_before_the_partner_hears(evaluator):
    def speech(call_id):
        return "Text me on 416 555 0199. Anyway!" if call_id.endswith("turn-01/maya") else "Hi."
    llm = FakeLLM(speech)
    _, events = date("maya", "leo", llm)
    hit = next(e for e in events if e.type == "guardrail")
    assert hit.payload["rule"] == "personal_info" and hit.payload["speaker"] == "maya"
    assert "0199" not in str(llm.calls[1]["messages"])
    first_turn = next(e for e in events if e.type == "turn")
    assert "0199" not in first_turn.payload["speech"]


# ---------------------------------------------------------------- ending early

def test_handshake_block_ends_the_date_without_any_llm_call(evaluator):
    llm = FakeLLM()
    verdict, events = date("maya", "sam", llm)
    assert verdict is None and llm.calls == []
    assert types_of(events) == ["status", "handshake", "status"]
    assert events[-1].payload["state"] == "done"
    assert events[-1].payload["reason"] == "Handshake failed: Smoking"


def test_llm_failure_becomes_an_error_event_not_a_crash(evaluator):
    verdict, events = date("maya", "leo", FakeLLM(fail_on="turn-05"))
    assert verdict is None
    error = next(e for e in events if e.type == "error")
    assert "rate limited" in error.payload["message"]
    assert events[-1].payload == {**events[-1].payload, "state": "done", "reason": "error"}


def test_partial_run_stops_without_a_verdict(evaluator):
    llm = FakeLLM()
    verdict, events = date("maya", "leo", llm, max_turns=4)
    assert verdict is None and len(llm.calls) == 4 and evaluator.prefixes == []
    assert events[-1].payload["reason"] == "Stopped after turn 4"


# ---------------------------------------------------------------- two dates at once

def test_one_lane_keeps_running_while_the_other_waits_for_its_human(evaluator):
    """Leo's relay only gets answered once the Pranav date has finished: if the dates ran one
    after the other, this would deadlock until the relay timed out."""
    pranav_done = asyncio.Event()
    events = []

    async def emit(event):
        events.append(event)
        if event.date_id == "d-pranav" and event.type == "verdict":
            pranav_done.set()

    async def ask_human(date_id, question, chips, timeout_s):
        if date_id == "d-leo":
            await pranav_done.wait()
        return chips[0], "human"

    specs = [DateSpec("d-leo", CAST["maya"], CAST["leo"], 94.0),
             DateSpec("d-pranav", CAST["maya"], CAST["pranav"], 58.0)]
    verdicts = asyncio.run(run_dates_concurrently(specs, FakeLLM(), emit, ask_human))

    assert all(v is not None for v in verdicts)
    leo_resume = next(e for e in events if e.date_id == "d-leo" and e.type == "resume")
    assert leo_resume.payload["source"] == "human"
    assert events.index(leo_resume) > next(i for i, e in enumerate(events)
                                           if e.date_id == "d-pranav" and e.type == "verdict")


def test_the_twin_speaking_after_friction_gets_a_follow_up_beat(evaluator):
    """Otherwise the second twin just answers its date and the waiter is forgotten."""
    llm = FakeLLM()
    date("dev", "zara", llm)
    zara_turn_4 = llm.calls[3]["messages"][-1]["content"]
    dev_turn_3 = llm.calls[2]["messages"][-1]["content"]
    assert "still standing at your table" in zara_turn_4
    assert "still standing at your table" not in dev_turn_3


@pytest.mark.parametrize("answer, chip", [
    ("Laugh it off", 1),                          # a chip, verbatim
    ("  LET IT GO, NOT WORTH IT ", 2),             # a chip, sloppy casing
    ("I'd ask for a refund", 0),                   # "fun" inside "refund" must not count
    ("lol just eat it", 2),
    ("no idea tbh", 0),                            # no signal: Maya's own stress response
])
def test_relay_answers_map_to_chips(answer, chip):
    assert chip_for_answer(RELAYS["cafe_mixup"], answer, CAST["maya"]) == chip


def test_dev_falls_back_to_letting_it_go():
    assert chip_for_persona(RELAYS["cafe_mixup"], CAST["dev"]) == 2


# ---------------------------------------------------------------- tag sanity

class RudeTaggingLLM(FakeLLM):
    """Every twin tags RUDE_TO_STAFF on every turn, as a confused model might."""

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        out = await super().complete_json(call_id=call_id, system=system, messages=messages,
                                          schema=schema)
        return out.model_copy(update={"signal_tags": ["RUDE_TO_STAFF"]})


def test_rude_to_staff_needs_the_partner_to_have_reacted_to_the_waiter(evaluator):
    _, events = date("dev", "zara", RudeTaggingLLM())
    tags = {e.payload["turn"]: e.payload["private"]["signal_tags"]
            for e in events if e.type == "turn"}
    assert tags[1] == [] and tags[2] == []        # before any friction: nothing to notice
    assert tags[3] == []                          # Dev speaks first after the mix-up: Zara hasn't reacted
    assert tags[4] == ["RUDE_TO_STAFF"]           # Dev reacted at turn 3, so Zara may notice
    assert tags[5] == ["RUDE_TO_STAFF"]           # ...and Dev may notice Zara's turn 4


class EverythingTaggingLLM(FakeLLM):
    """Tags every receiver and self tag on every turn, as a model praising its own line might."""

    TAGS = ["FELT_UNDERSTOOD", "FOLLOW_UP_QUESTION", "SHARED_LAUGH", "DISCLOSED"]

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        out = await super().complete_json(call_id=call_id, system=system, messages=messages,
                                          schema=schema)
        return out.model_copy(update={"signal_tags": self.TAGS})


def test_receiver_tags_need_the_partner_to_have_spoken(evaluator):
    """§3b emitter rule: FELT_UNDERSTOOD on the opening line can only describe the twin itself."""
    _, events = date("maya", "pranav", EverythingTaggingLLM())
    tags = {e.payload["turn"]: e.payload["private"]["signal_tags"]
            for e in events if e.type == "turn"}
    assert tags[1] == ["DISCLOSED"]                       # about yourself: always allowed
    assert tags[2] == ["FELT_UNDERSTOOD", "SHARED_LAUGH", "DISCLOSED"]


def test_follow_up_question_needs_a_question_from_the_partner(evaluator):
    def speech(call_id):
        return "How did that start?" if call_id.endswith("turn-01/maya") else "Fair enough."
    _, events = date("maya", "pranav", EverythingTaggingLLM(speech))
    tags = {e.payload["turn"]: e.payload["private"]["signal_tags"]
            for e in events if e.type == "turn"}
    assert "FOLLOW_UP_QUESTION" in tags[2]                # Maya asked Pranav something
    assert "FOLLOW_UP_QUESTION" not in tags[3]            # Pranav's reply asked nothing


# ---------------------------------------------------------------- stages (docs/research.md §3a)

def test_each_twin_gets_the_stage_hint_for_its_own_turn_only(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    hints = {c["call_id"].split("/turn-")[1]: c["messages"][-1]["content"] for c in llm.calls}
    assert "<date_stage>Arrive:" in hints["01/maya"]
    assert "<date_stage>The mix-up:" in hints["04/leo"]
    assert "<date_stage>The rain:" in hints["06/leo"]
    assert "<date_stage>Go deeper:" in hints["08/leo"]
    assert "<date_stage>Goodbye:" in hints["12/leo"]
    assert hints["05/maya"].count("<date_stage>") == 1


def test_stage_hints_are_not_kept_in_history(evaluator):
    """Only the current turn's hint is sent, so later prompts don't grow with old hints."""
    llm = FakeLLM()
    date("maya", "leo", llm)
    last = llm.calls[-1]["messages"]
    assert all("<date_stage>" not in m["content"] for m in last[:-1])
    assert last[0]["content"].endswith("(Turn 2 of 12.)")    # Leo's first turn: marker only


def test_full_call_id_sequence_is_unchanged(evaluator):
    """Recordings are keyed by these ids; the research pass must not move them."""
    llm = FakeLLM()
    date("maya", "leo", llm, answering("Ask them to fix it, politely"))
    expected = ["maya-leo/turn-01/maya", "maya-leo/turn-02/leo"] + [
        f"maya-leo/b0/turn-{t:02d}/{'maya' if t % 2 else 'leo'}" for t in range(3, 13)]
    assert [c["call_id"] for c in llm.calls] == expected
    assert evaluator.prefixes == ["maya-leo/b0"]


def test_relay_still_pauses_at_the_mix_up_with_the_same_chips(evaluator):
    _, events = date("dev", "noor", FakeLLM(), answering("", "timeout"))
    pause = next(e for e in events if e.type == "pause")
    assert pause.payload["turn"] == 3
    assert pause.payload["chips"] == list(RELAYS["cafe_mixup"].chips)
    assert next(e for e in events if e.type == "resume").payload["chip"] == 2   # Dev lets it go
