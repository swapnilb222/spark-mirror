"""Date engine tests: a scripted fake LLM and a fake evaluator, no network, no key."""

import asyncio
import sys
import types

import pytest

from app.db import load_personas
from app.llm import LLMUnavailableError
from app.models import Persona, TurnOutput, Verdict, Vote
from app.photo_gate import GATE_CHIPS
from app.orchestrator import DateSpec, TwinSeat, run_date, run_dates_concurrently
from app.prompts import CHECKPOINTS, DATE_TURNS, chip_for_answer, chip_for_persona

CAST = {p["id"]: Persona(**p) for p in load_personas()}
MIXUP, RAIN, QUIET, FINAL = CHECKPOINTS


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
    fake.checkpoints = None
    fake.running_chemistry = lambda outputs: 50.0 + len(outputs)

    async def evaluate(a, b, turns, llm, call_prefix, checkpoints=None):
        fake.prefixes.append(call_prefix)
        fake.checkpoints = checkpoints
        votes = [Vote(persona_id=p.id, yes=True, reason="ok") for p in (a, b)]
        return Verdict(paper_score=90, chemistry_score=70, clash_type=None, summary="fine",
                       evidence=[], votes=votes, intro_unlocked=True)

    fake.evaluate = evaluate
    monkeypatch.setitem(sys.modules, "app.evaluator", fake)
    return fake


def answering(*answers: str, source: str = "human", gate: int | None = 0):
    """ask_human that gives answers[i] at the i-th checkpoint (the last one repeats). The photo
    gate (after the votes) gets chip `gate` (0 = yes); gate=None answers it like a checkpoint."""
    asked = []

    async def ask_human(date_id, question, chips, timeout_s):
        if gate is not None and tuple(chips) == GATE_CHIPS:
            return chips[gate], source
        asked.append(question)
        return answers[min(len(asked), len(answers)) - 1], source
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


def of_type(events, kind):
    return [e.payload for e in events if e.type == kind]


def prompt_of(llm, suffix):
    """The last user message of the call whose id ends with `suffix`."""
    return next(c for c in llm.calls if c["call_id"].endswith(suffix))["messages"][-1]["content"]


# ---------------------------------------------------------------- the full flow

def test_full_date_has_three_scenes_and_18_turns(evaluator):
    verdict, events = date("maya", "leo", FakeLLM())
    kinds = types_of(events)

    assert verdict.intro_unlocked
    assert kinds[:2] == ["status", "handshake"]
    assert kinds.count("turn") == DATE_TURNS == 18
    assert [(d["turn"], d["kind"]) for d in of_type(events, "director")] == [
        (3, "cafe_mixup"), (7, "scene_change"), (7, "rainstorm"),
        (13, "scene_change"), (13, "quiet_moment")]
    # c1 pauses before turn 3 is spoken, and the date resumes after the answer.
    pause, resume = kinds.index("pause"), kinds.index("resume")
    first_turn_3 = next(i for i, e in enumerate(events) if e.type == "turn" and e.payload["turn"] == 3)
    assert kinds.index("director") < pause < resume < first_turn_3
    # c4 comes after the goodbye and before the votes.
    last_turn = max(i for i, k in enumerate(kinds) if k == "turn")
    # then the photo gate (an intro-eligible date): both humans see a photo before the verdict.
    assert kinds[last_turn + 1:] == ["pause", "status", "resume", "status", "checkpoint",
                                     "vote", "vote", "photo_gate", "status", "photo_answer",
                                     "status", "verdict", "status"]
    assert events[-1].payload["state"] == "done"


def test_turns_alternate_with_the_demo_human_opening(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    assert [t["speaker"] for t in of_type(events, "turn")] == ["maya", "leo"] * 9


def test_turn_payload_matches_the_contract(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    turn = of_type(events, "turn")[0]
    assert set(turn) == {"turn", "speaker", "speaker_name", "speech", "private", "chemistry"}
    assert turn["chemistry"] == 51.0
    TurnOutput.model_validate(turn["private"])


def test_status_carries_partner_and_paper_score(evaluator):
    _, events = date("maya", "leo", FakeLLM(), paper_score=94.0)
    assert events[0].payload == {"state": "running", "paper_score": 94.0,
                                 "partner": {"id": "leo", "name": "Leo", "city": "Melbourne"}}


# ---------------------------------------------------------------- four checkpoints, both humans

def test_four_checkpoints_in_order_each_with_both_sides(evaluator):
    _, events = date("maya", "leo", FakeLLM(), answering("Laugh it off", "Run for it, it's fun",
                                                         "Share something of my own back",
                                                         "Yes, I'm curious"))
    cps = of_type(events, "checkpoint")
    assert [(c["checkpoint"], c["turn"]) for c in cps] == [(1, 3), (2, 7), (3, 13), (4, 18)]
    assert [p["checkpoint"] for p in of_type(events, "pause")] == [1, 2, 3, 4]
    assert [r["checkpoint"] for r in of_type(events, "resume")] == [1, 2, 3, 4]
    for cp in cps:
        assert [a["side"] for a in cp["answers"]] == ["a", "b"]
        assert [a["persona_id"] for a in cp["answers"]] == ["maya", "leo"]
        assert cp["answers"][0]["source"] == "human"
        assert cp["answers"][1]["source"] == "persona"
    assert [c["answers"][0]["chip"] for c in cps] == [1, 1, 1, 0]
    assert evaluator.checkpoints == cps            # the decision sees both humans' answers


def test_checkpoint_event_shape(evaluator):
    _, events = date("dev", "clara", FakeLLM(), answering("", source="timeout"))
    c1 = of_type(events, "checkpoint")[0]
    assert set(c1) == {"checkpoint", "turn", "question", "answers"}
    assert c1["question"] == MIXUP.question
    for answer in c1["answers"]:
        assert set(answer) == {"side", "persona_id", "answer", "chip", "source", "valence"}
        assert answer["answer"] == MIXUP.chips[answer["chip"]]
        assert answer["valence"] == MIXUP.valences[answer["chip"]]
    pause = of_type(events, "pause")[0]
    assert set(pause) == {"kind", "turn", "question", "chips", "deadline_s", "checkpoint"}
    assert pause["kind"] == "checkpoint"
    assert set(of_type(events, "resume")[0]) == {"kind", "turn", "answer", "source", "chip",
                                                 "checkpoint"}


def test_final_checkpoint_is_direct_with_the_contract_chips(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    c4 = of_type(events, "pause")[-1]
    assert c4["checkpoint"] == 4 and c4["turn"] == 18
    assert c4["question"] == "After tonight, would you want to meet them?"
    assert c4["chips"] == ["Yes, I'm curious", "Maybe, not sure", "No, not for me"]


def test_the_partner_answers_from_its_persona_without_pausing(evaluator):
    """Leo laughs off the mix-up, runs for it in the rain and lightens a personal moment."""
    _, events = date("maya", "leo", FakeLLM())
    leo = [c["answers"][1] for c in of_type(events, "checkpoint")]
    assert [a["answer"] for a in leo[:3]] == ["Laugh it off", "Run for it, it's fun",
                                               "Lighten the mood a bit"]
    assert all(a["source"] == "persona" for a in leo)
    assert len(of_type(events, "pause")) == 4      # only A's human is ever waited for


def test_c4_without_an_answer_follows_how_the_twin_felt(evaluator):
    """The fake chemistry for 9 own turns is 59: between 'maybe' (45) and 'yes' (60)."""
    _, events = date("maya", "leo", FakeLLM(), answering("", source="timeout"))
    c4 = of_type(events, "checkpoint")[-1]
    assert [(a["answer"], a["source"]) for a in c4["answers"]] == [
        ("Maybe, not sure", "timeout"), ("Maybe, not sure", "persona")]


def test_c4_steers_nothing(evaluator):
    """c4 comes after the last turn, adds no branch digit and reaches no twin."""
    llm = FakeLLM()
    date("maya", "leo", llm, answering("Laugh it off", "Run for it, it's fun",
                                       "Share something of my own back", "No, not for me"))
    assert evaluator.prefixes == ["maya-leo/b111"]
    assert "No, not for me" not in str([c["messages"] for c in llm.calls])


# ---------------------------------------------------------------- branching and call ids

def test_call_ids_carry_one_branch_digit_per_steering_checkpoint(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm, answering("Laugh it off", "Find somewhere dry and make a plan",
                                       "Lighten the mood a bit", "Yes, I'm curious"))
    ids = [c["call_id"] for c in llm.calls]
    assert ids[:3] == ["maya-leo/turn-01/maya", "maya-leo/turn-02/leo", "maya-leo/b1/turn-03/maya"]
    assert ids[5] == "maya-leo/b1/turn-06/leo"
    assert ids[6] == "maya-leo/b10/turn-07/maya"
    assert ids[11] == "maya-leo/b10/turn-12/leo"
    assert ids[12] == "maya-leo/b102/turn-13/maya"
    assert ids[-1] == "maya-leo/b102/turn-18/leo"
    assert evaluator.prefixes == ["maya-leo/b102"]
    assert not any("#" in i for i in ids)


def test_full_call_id_sequence(evaluator):
    """Recordings are keyed by these ids."""
    llm = FakeLLM()
    date("maya", "leo", llm, answering("Ask them to fix it, politely"))
    expected = ["maya-leo/turn-01/maya", "maya-leo/turn-02/leo"]
    for t in range(3, 19):
        seg = "0" if t < 7 else "00" if t < 13 else "000"
        expected.append(f"maya-leo/b{seg}/turn-{t:02d}/{'maya' if t % 2 else 'leo'}")
    assert [c["call_id"] for c in llm.calls] == expected
    assert evaluator.prefixes == ["maya-leo/b000"]


def test_free_text_answer_maps_to_a_chip_and_reaches_only_the_asking_twin(evaluator):
    llm = FakeLLM()
    _, events = date("maya", "leo", llm, answering("honestly I'd just send it back"))
    resume = of_type(events, "resume")[0]
    assert resume == {"kind": "checkpoint", "turn": 3, "answer": "honestly I'd just send it back",
                      "source": "human", "chip": 0, "checkpoint": 1}
    assert "send it back" in prompt_of(llm, "turn-03/maya")
    leo_prompts = str([c["messages"] for c in llm.calls if c["call_id"].endswith("/leo")])
    assert "send it back" not in leo_prompts


def test_persona_answers_never_become_notes(evaluator):
    """B's persona answer (and A's timeout) only restate the twin: no private note. Zara's
    words map to "Ask them to fix it, politely", and saying so could soften her snap."""
    llm = FakeLLM()
    _, events = date("dev", "zara", llm, answering("", source="timeout"))
    assert of_type(events, "checkpoint")[0]["answers"][1]["answer"] == "Ask them to fix it, politely"
    assert "Your companion just asked" not in str([c["messages"] for c in llm.calls])


def test_timeout_falls_back_to_the_twins_own_stress_response(evaluator):
    llm = FakeLLM()
    _, events = date("maya", "leo", llm, answering("", source="timeout"))
    # Maya's twin "needs a plan" -> she would ask them to fix it.
    assert of_type(events, "resume")[0] == {"kind": "checkpoint", "turn": 3,
                                            "answer": "Ask them to fix it, politely",
                                            "source": "timeout", "chip": 0, "checkpoint": 1}
    assert "private_note" not in str(llm.calls[2]["messages"])


def test_a_relay_that_raises_is_treated_as_a_timeout(evaluator):
    async def broken(*args):
        raise RuntimeError("socket closed")
    verdict, events = date("maya", "leo", FakeLLM(), broken)
    assert verdict is not None
    assert {r["source"] for r in of_type(events, "resume")} == {"timeout"}


def test_status_goes_awaiting_human_during_each_pause(evaluator):
    _, events = date("maya", "leo", FakeLLM())
    states = [p["state"] for p in of_type(events, "status")]
    assert states == ["running"] + ["awaiting_human", "running"] * 5 + ["done"]   # 4 checkpoints + gate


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


def test_both_twins_hear_every_director_scene(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    assert "wrong order" in prompt_of(llm, "turn-03/maya") and "wrong order" in prompt_of(llm, "turn-04/leo")
    for suffix in ("turn-07/maya", "turn-08/leo"):
        assert "downpour" in prompt_of(llm, suffix) and "walk along the river" in prompt_of(llm, suffix)
    for suffix in ("turn-13/maya", "turn-14/leo"):
        assert "bookshop" in prompt_of(llm, suffix) and "talk slows down" in prompt_of(llm, suffix)


def test_guardrail_redacts_before_the_partner_hears(evaluator):
    def speech(call_id):
        return "Text me on 416 555 0199. Anyway!" if call_id.endswith("turn-01/maya") else "Hi."
    llm = FakeLLM(speech)
    _, events = date("maya", "leo", llm)
    hit = of_type(events, "guardrail")[0]
    assert hit["rule"] == "personal_info" and hit["speaker"] == "maya"
    assert "0199" not in str(llm.calls[1]["messages"])
    assert "0199" not in of_type(events, "turn")[0]["speech"]


# ---------------------------------------------------------------- memory across scenes

def test_earlier_scenes_are_compressed_and_the_current_one_kept_verbatim(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    leo_18 = next(c for c in llm.calls if c["call_id"].endswith("turn-18/leo"))["messages"]
    first = leo_18[0]["content"]
    assert first.startswith("<earlier>") and "At the café:" in first and "The walk:" in first
    assert "(The waiter brought the wrong order.)" in first
    # Only this scene is verbatim: Leo's turns 14 and 16 are his only assistant messages.
    assert sum(m["role"] == "assistant" for m in leo_18) == 2
    # The partner's lines in memory stay wrapped as speech (prompt-injection defence).
    assert "They said: <partner_utterance>line for maya-leo/turn-01/maya</partner_utterance>" in first
    # Leo still remembers his own thoughts from the café, never Maya's.
    assert "SECRET thought of leo" in first and "SECRET thought of maya" not in first


def test_the_line_to_answer_is_still_verbatim_after_a_scene_change(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    maya_7 = prompt_of(llm, "turn-07/maya")
    assert "<partner_utterance>line for maya-leo/b1/turn-06/leo</partner_utterance>" in maya_7


def test_seat_memory_holds_one_block_per_finished_scene():
    seat = TwinSeat(CAST["maya"], "system")
    seat.hear_partner("hello there")
    seat.next_messages()
    seat.remember(TurnOutput(internal_thought="nice", speech="hi"))
    seat.close_scene("At the café")
    assert seat.messages == [] and len(seat.memories) == 1
    assert seat.memories[0].startswith("At the café:\n- They said:")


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
    error = of_type(events, "error")[0]
    assert "rate limited" in error["message"]
    assert events[-1].payload == {**events[-1].payload, "state": "done", "reason": "error"}


def test_partial_run_stops_without_a_verdict_or_c4(evaluator):
    llm = FakeLLM()
    verdict, events = date("maya", "leo", llm, max_turns=8)
    assert verdict is None and len(llm.calls) == 8 and evaluator.prefixes == []
    assert [c["checkpoint"] for c in of_type(events, "checkpoint")] == [1, 2]
    assert events[-1].payload["reason"] == "Stopped after turn 8"


# ---------------------------------------------------------------- two dates at once

def test_one_lane_keeps_running_while_the_other_waits_for_its_human(evaluator):
    """Leo's c1 only gets answered once the Pranav date has finished: if the dates ran one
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
    """Otherwise the second twin just answers its date and the moment passes."""
    llm = FakeLLM()
    date("dev", "zara", llm)
    assert "still standing at your table" in prompt_of(llm, "turn-04/zara")
    assert "still standing at your table" not in prompt_of(llm, "turn-03/dev")
    assert "still hammering the awning" in prompt_of(llm, "turn-08/zara")
    assert "still quiet in the corner" in prompt_of(llm, "turn-14/zara")


# ---------------------------------------------------------------- answers -> chips

@pytest.mark.parametrize("answer, chip", [
    ("Laugh it off", 1),                          # a chip, verbatim
    ("  LET IT GO, NOT WORTH IT ", 2),             # a chip, sloppy casing
    ("I'd ask for a refund", 0),                   # "fun" inside "refund" must not count
    ("lol just eat it", 2),
    ("no idea tbh", 0),                            # no signal: Maya's own stress response
])
def test_mixup_answers_map_to_chips(answer, chip):
    assert chip_for_answer(MIXUP, answer, CAST["maya"]) == chip


@pytest.mark.parametrize("answer, chip", [
    ("No.", 2), ("yes!", 0), ("maybe", 1), ("not sure tbh", 1), ("nope", 2),
    ("I'm curious, sure", 0), ("No, not for me", 2),
])
def test_final_answers_map_to_chips(answer, chip):
    assert chip_for_answer(FINAL, answer, CAST["maya"]) == chip


@pytest.mark.parametrize("person, chips", [
    ("maya", [0, 0, 0]), ("dev", [2, 2, 0]), ("leo", [1, 1, 2]), ("pranav", [0, 0, 0]),
    ("zara", [0, 1, 2]), ("noor", [0, 0, 0]), ("clara", [2, 2, 0]),
])
def test_persona_chips_at_each_steering_checkpoint(person, chips):
    """Dev and Clara both let the mix-up go and both wait out the rain: nobody plans."""
    assert [chip_for_persona(cp, CAST[person]) for cp in (MIXUP, RAIN, QUIET)] == chips


@pytest.mark.parametrize("feel, chip", [(80, 0), (60, 0), (50, 1), (45, 1), (30, 2)])
def test_final_persona_chip_follows_the_twins_feel(feel, chip):
    assert chip_for_persona(FINAL, CAST["leo"], feel) == chip


# ---------------------------------------------------------------- tag sanity

class RudeTaggingLLM(FakeLLM):
    """Every twin tags RUDE_TO_STAFF on every turn, as a confused model might."""

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        out = await super().complete_json(call_id=call_id, system=system, messages=messages,
                                          schema=schema)
        return out.model_copy(update={"signal_tags": ["RUDE_TO_STAFF"]})


def test_rude_to_staff_needs_the_partner_to_have_reacted_to_the_waiter(evaluator):
    _, events = date("dev", "zara", RudeTaggingLLM())
    tags = {t["turn"]: t["private"]["signal_tags"] for t in of_type(events, "turn")}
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
    tags = {t["turn"]: t["private"]["signal_tags"] for t in of_type(events, "turn")}
    assert tags[1] == ["DISCLOSED"]                       # about yourself: always allowed
    assert tags[2] == ["FELT_UNDERSTOOD", "SHARED_LAUGH", "DISCLOSED"]


def test_follow_up_question_needs_a_question_from_the_partner(evaluator):
    def speech(call_id):
        return "How did that start?" if call_id.endswith("turn-01/maya") else "Fair enough."
    _, events = date("maya", "pranav", EverythingTaggingLLM(speech))
    tags = {t["turn"]: t["private"]["signal_tags"] for t in of_type(events, "turn")}
    assert "FOLLOW_UP_QUESTION" in tags[2]                # Maya asked Pranav something
    assert "FOLLOW_UP_QUESTION" not in tags[3]            # Pranav's reply asked nothing


# ---------------------------------------------------------------- stages (docs/research.md §3a)

def test_each_twin_gets_the_stage_hint_for_its_own_turn_only(evaluator):
    llm = FakeLLM()
    date("maya", "leo", llm)
    hints = {c["call_id"].split("/turn-")[1]: c["messages"][-1]["content"] for c in llm.calls}
    assert "<date_stage>Arrive:" in hints["01/maya"]
    assert "<date_stage>The mix-up:" in hints["04/leo"]
    assert "<date_stage>The rain:" in hints["07/maya"]
    assert "<date_stage>Go deeper:" in hints["10/leo"]
    assert "<date_stage>The quiet moment:" in hints["14/leo"]
    assert "<date_stage>Goodbye:" in hints["18/leo"]
    assert hints["05/maya"].count("<date_stage>") == 1


def test_stage_hints_are_not_kept_in_history(evaluator):
    """Only the current turn's hint is sent, so later prompts don't grow with old hints."""
    llm = FakeLLM()
    date("maya", "leo", llm)
    for call in llm.calls:
        assert all("<date_stage>" not in m["content"] for m in call["messages"][:-1])
    assert "(Turn 2 of 18.)" in prompt_of(llm, "turn-02/leo")


def test_c1_still_pauses_at_the_mix_up_with_the_same_chips(evaluator):
    _, events = date("dev", "noor", FakeLLM(), answering("", source="timeout"))
    pause = of_type(events, "pause")[0]
    assert pause["turn"] == 3 and pause["checkpoint"] == 1
    assert pause["chips"] == ["Ask them to fix it, politely", "Laugh it off", "Let it go, not worth it"]
    assert of_type(events, "resume")[0]["chip"] == 2   # Dev lets it go


# ---------------------------------------------------------------- prompt size (Groq free tier)

class LongWindedLLM(FakeLLM):
    """Realistic, slightly long replies (a ~290-char line, a ~120-char thought and a ~110-char
    read on the partner every turn)."""
    SPEECH = ("Honestly that sounds lovely, and it reminds me of the summer I spent fixing up my "
              "grandmother's balcony garden, which mostly meant arguing with tomatoes. What was "
              "the best part of it for you, though? I always want the small details more than "
              "the big picture.")
    THOUGHT = ("They seem genuinely warm and I like that they asked a real question; I'm a little "
               "nervous but it's going well so far.")
    READ = ("Warm and curious, asks real follow-ups, but hasn't said what they actually want "
            "yet; maybe guarded underneath.")

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        from app.llm import describe_schema
        size = len(system) + len(describe_schema(schema)) + sum(len(m["content"]) for m in messages)
        self.calls.append({"call_id": call_id, "size": size, "messages": messages})
        return schema(internal_thought=self.THOUGHT, speech=self.SPEECH, read_on_partner=self.READ,
                      signal_tags=["FELT_UNDERSTOOD", "DISCLOSED"], vibe_delta=0.2)


# Before the redesign the turn-12 prompt was ~9.3k chars (maya-leo); an 18-turn date may cost at
# most ~1.3x that per call, or two concurrent dates overrun 8000 tokens a minute. 1.33x since
# every reply also carries a ~110-char read on the partner (the twin's history keeps its last
# few); the spoken-talk rules make real lines much shorter than this test's 290 chars.
PROMPT_BUDGET_CHARS = int(1.33 * 9300)


def test_every_turn_prompt_stays_inside_the_token_budget(evaluator):
    llm = LongWindedLLM()
    date("maya", "leo", llm, answering("Laugh it off"))
    sizes = {int(c["call_id"].split("/turn-")[1][:2]): c["size"] for c in llm.calls}
    assert len(sizes) == 18
    assert max(sizes.values()) <= PROMPT_BUDGET_CHARS, sizes
    # Compression works: entering a new scene makes the prompt shorter, not longer.
    assert sizes[7] < sizes[6] and sizes[13] < sizes[12] + 200


def test_a_whole_scene_compresses_to_a_short_memory(evaluator):
    llm = LongWindedLLM()
    date("maya", "leo", llm, answering("Laugh it off"))
    first = next(c for c in llm.calls if c["call_id"].endswith("turn-18/leo"))["messages"][0]
    memory = first["content"].split("</earlier>")[0]
    assert len(memory) < 2 * 2000      # two finished scenes, each well under 2k chars
