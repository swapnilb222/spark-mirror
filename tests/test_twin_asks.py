"""A's twin asks its own human mid-date, reads its partner, and the companion learns from both.

Scripted fake LLM and fake evaluator (as in test_orchestrator.py), plus the real recordings for
the replay check: no network, no key.
"""

import asyncio
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.cli import scripted_answer
from app.companion import remember_learned, state_from_persona, twin_from_traits
from app.dates import DateHub
from app.db import init_db, load_personas
from app.evaluator import transcript_for
from app.llm import RECORDINGS_DIR, ReplayProvider, parse_reply
from app.main import app, public_events
from app.models import MAX_LEARNED, AskHuman, Learned, Persona, TurnOutput, Verdict, Vote
from app.orchestrator import run_date
from app.photo_gate import GATE_CHIPS
from app.prompts import (CHECKPOINTS, ask_chip_for_answer, ask_chip_for_persona,
                         ask_invite, chip_for_persona, twin_system_prompt)
from app.privacy import Mask

CAST = {p["id"]: Persona(**p) for p in load_personas()}
ROOT = Path(__file__).resolve().parent.parent

KIDS = {"about": "whether Maya wants kids soon", "question": "Random one: kids someday, or not "
        "really your thing?", "chips": ["Someday, yes", "Not for me", "Haven't decided"]}


class AskingLLM:
    """Every twin turn asks its human (on the turns listed in `ask_on`, by both sides), and
    carries a read on the partner. Records each call."""

    def __init__(self, ask_on=range(1, 19), ask=KIDS, read="Easygoing on the surface, avoids "
                 "decisions when it counts."):
        self.calls: list[dict] = []
        self.ask_on, self.ask, self.read = set(ask_on), ask, read
        self.mode = "replay"

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        self.calls.append({"call_id": call_id, "system": system, "messages": messages})
        turn = int(call_id.split("/turn-")[1][:2]) if "/turn-" in call_id else 0
        speaker = call_id.rsplit("/", 1)[-1]
        return schema.model_validate({
            "internal_thought": f"thought of {speaker}", "speech": f"line {call_id}",
            "signal_tags": [], "vibe_delta": 0.1, "read_on_partner": f"{self.read} ({speaker})",
            "ask_human": self.ask if turn in self.ask_on else None})

    async def complete_text(self, *, call_id, system, messages, **kwargs):
        return "text"


@pytest.fixture
def evaluator(monkeypatch):
    fake = types.ModuleType("app.evaluator")
    fake.prefixes = []
    fake.running_chemistry = lambda outputs: 50.0

    async def evaluate(a, b, turns, llm, call_prefix, checkpoints=None):
        fake.prefixes.append(call_prefix)
        votes = [Vote(persona_id=p.id, yes=False, reason="meh") for p in (a, b)]
        return Verdict(paper_score=90, chemistry_score=40, clash_type=None, summary="no",
                       evidence=[], votes=votes, intro_unlocked=False)

    fake.evaluate = evaluate
    monkeypatch.setitem(sys.modules, "app.evaluator", fake)
    return fake


def answers(checkpoint=1, ask="Someday, yes", source="human"):
    """Checkpoints get chip `checkpoint`; the twin's questions get the text `ask`."""
    questions = {cp.question for cp in CHECKPOINTS}

    async def ask_human(date_id, question, chips, timeout_s):
        if tuple(chips) == GATE_CHIPS:
            return chips[0], "human"
        return (chips[checkpoint] if question in questions else ask), source
    return ask_human


def date(llm, ask_human=None, a="maya", b="leo"):
    events = []

    async def emit(event):
        events.append(event)

    asyncio.run(run_date(f"{a}-{b}", CAST[a], CAST[b], llm, emit, ask_human or answers()))
    return events


def of(events, type_, **match):
    return [e.payload for e in events if e.type == type_
            and all(e.payload.get(k) == v for k, v in match.items())]


def prompt(llm, suffix):
    return next(c for c in llm.calls if c["call_id"].endswith(suffix))["messages"][-1]["content"]


# ---------------------------------------------------------------- which asks are honoured

def test_only_a_is_asked_at_most_twice_and_never_near_another_pause(evaluator):
    """Both twins ask every turn. Checkpoints pause after 2, 6, 12 and 18 spoken turns; an ask
    needs more than two turns of space, after turn 2 and before 17: A's turns 9 and 15."""
    events = date(AskingLLM())
    asks = of(events, "pause", kind="twin_ask")
    assert [p["turn"] for p in asks] == [9, 15]
    # Unhonoured asks (B's, or A's outside the window) never reach the curtain.
    honoured = {t["turn"] for t in of(events, "turn") if t["private"]["ask_human"]}
    assert honoured == {9, 15}


def test_b_never_gets_a_pause_even_when_it_asks(evaluator):
    events = date(AskingLLM(ask_on={10, 14}))
    assert not of(events, "pause", kind="twin_ask")
    assert all(t["private"]["ask_human"] is None for t in of(events, "turn"))


def test_only_a_is_invited_and_only_on_the_turns_it_may_ask(evaluator):
    llm = AskingLLM(ask_on=())
    date(llm)
    invited = sorted(int(c["call_id"].split("/turn-")[1][:2]) for c in llm.calls
                     if "ask_human" in c["messages"][-1]["content"])
    assert invited == [9, 15]
    assert all("ask_human" not in c["system"] for c in llm.calls)   # not in the system prompt


def test_an_ask_that_gives_the_date_away_is_dropped(evaluator):
    for question in ("Would you date someone like Leo?", "How's your date going tonight?"):
        events = date(AskingLLM(ask_on={9}, ask={**KIDS, "question": question}))
        assert not of(events, "pause", kind="twin_ask"), question


# ---------------------------------------------------------------- the flow and its payloads

def test_ask_pause_resume_learned_and_the_note_reach_only_a(evaluator):
    llm = AskingLLM(ask_on={9})
    events = date(llm)
    kinds = [(e.type, e.payload.get("kind")) for e in events]
    turn_9 = next(i for i, e in enumerate(events) if e.type == "turn" and e.payload["turn"] == 9)
    assert kinds[turn_9 + 1:turn_9 + 6] == [
        ("pause", "twin_ask"), ("status", None), ("resume", "twin_ask"),
        ("learned", "twin_ask"), ("status", None)]
    pause, resume, learned = (events[turn_9 + i].payload for i in (1, 3, 4))
    assert pause == {"kind": "twin_ask", "turn": 9, "question": KIDS["question"],
                     "chips": KIDS["chips"], "deadline_s": 20.0, "about": KIDS["about"],
                     "checkpoint": None}
    assert resume == {"kind": "twin_ask", "turn": 9, "answer": "Someday, yes", "source": "human",
                      "chip": 0, "checkpoint": None}
    assert learned == {"question": KIDS["question"], "answer": "Someday, yes", "kind": "twin_ask"}

    note = 'Maya said "Someday, yes". Use it in your own words if it fits.'
    assert note in prompt(llm, "turn-11/maya")
    assert all("Someday, yes" not in str(c["messages"]) for c in llm.calls if c["call_id"].endswith("/leo"))
    # The answer outlives the scene change: it is in Maya's memory of the walk at turn 13.
    first = next(c for c in llm.calls if c["call_id"].endswith("turn-13/maya"))["messages"][0]
    assert "Maya told your companion \"Someday, yes\"" in first["content"]


def test_a_timeout_takes_the_twins_own_guess_and_teaches_nothing(evaluator):
    llm = AskingLLM(ask_on={9})
    events = date(llm, answers(ask="", source="timeout"))
    resume = of(events, "resume", kind="twin_ask")[0]
    assert (resume["answer"], resume["source"], resume["chip"]) == ("", "timeout", 0)
    assert not of(events, "learned", kind="twin_ask")
    assert "No answer: go with your best guess of Maya." in prompt(llm, "turn-11/maya")


def test_answered_checkpoints_c1_to_c3_are_learned_but_not_c4_or_timeouts(evaluator):
    events = date(AskingLLM(ask_on=()))
    learned = of(events, "learned")
    assert [item["question"] for item in learned] == [cp.question for cp in CHECKPOINTS[:3]]
    assert {item["kind"] for item in learned} == {"checkpoint"}
    assert not of(date(AskingLLM(ask_on=()), answers(source="timeout")), "learned")


# ---------------------------------------------------------------- branch digits

def test_each_honoured_ask_adds_a_branch_digit_in_order(evaluator):
    """Chip 1 at c1 and c2, "haven't decided" (2) after turn 9, chip 1 at c3, 2 after 15."""
    llm = AskingLLM(ask_on={9, 15})
    date(llm, answers(ask="honestly I haven't decided"))
    ids = [c["call_id"] for c in llm.calls]
    assert "maya-leo/b11/turn-09/maya" in ids
    assert "maya-leo/b112/turn-10/leo" in ids
    assert "maya-leo/b1121/turn-13/maya" in ids
    assert "maya-leo/b11212/turn-16/leo" in ids
    assert evaluator.prefixes == ["maya-leo/b11212"]


@pytest.mark.parametrize("answer, chip", [
    ("Someday, yes", 0), ("  NOT FOR ME ", 1), ("haven't really decided tbh", 2),
    ("kids? definitely not for me", 1), ("yes, someday for sure", 0), ("pizza", None),
    ("", None),
])
def test_free_text_maps_to_a_chip_by_word_overlap(answer, chip):
    assert ask_chip_for_answer(KIDS["chips"], answer) == chip


def test_recordings_answer_asks_as_the_human_would():
    """Maya's twin says she plans everything; a planning chip wins over the twin's first guess."""
    chips = ["Go with the flow", "Plan it all ahead", "Depends"]
    assert ask_chip_for_persona(chips, CAST["maya"]) == 1
    assert ask_chip_for_persona(["Pizza", "Sushi"], CAST["maya"]) == 0   # nothing to go on


# ---------------------------------------------------------------- old recordings replay unchanged

class Watching:
    """Wraps the replay provider and notes every call id it is asked for."""

    def __init__(self, inner):
        self.inner, self.ids = inner, []
        self.mode = inner.mode

    async def complete_json(self, **kwargs):
        self.ids.append(kwargs["call_id"])
        return await self.inner.complete_json(**kwargs)

    async def complete_text(self, **kwargs):
        self.ids.append(kwargs["call_id"])
        return await self.inner.complete_text(**kwargs)


@pytest.mark.parametrize("a, b", [("maya", "pranav"), ("maya", "leo"), ("dev", "zara"),
                                   ("dev", "clara")])
def test_every_recording_replays_exactly_on_its_recorded_path(a, b):
    """Each recording, old (no asks) or new (the twin asks its human), replays with every call
    hitting its own recording (no branch fallback) when answered the way the recorder did: each
    human's own persona chips, and a twin's question answered with the persona's likeliest chip."""
    replay = ReplayProvider.load(RECORDINGS_DIR)
    pair = {k: v for k, v in replay.recordings.items() if k.startswith(f"{a}-{b}/")}
    if not pair:
        pytest.skip(f"no recording for {a}-{b}")
    recorded_ask = any('"ask_human":{' in v.replace(" ", "") for v in pair.values())
    llm = Watching(replay)
    path = "".join(str(chip_for_persona(cp, CAST[a])) for cp in CHECKPOINTS[:3])
    by_question = {cp.question: int(d) for cp, d in zip(CHECKPOINTS, path)}

    async def ask_human(date_id, question, chips, timeout_s):
        if question in by_question:
            return chips[by_question[question]], "human"
        if question in {cp.question for cp in CHECKPOINTS} or tuple(chips) == GATE_CHIPS:
            return "", "timeout"
        return chips[ask_chip_for_persona(chips, CAST[a])], "human"     # the twin asked

    events = date(llm, ask_human, a, b)
    assert not of(events, "error")
    assert of(events, "verdict")
    assert all(i in replay.recordings for i in llm.ids), [i for i in llm.ids
                                                         if i not in replay.recordings]
    assert bool(of(events, "pause", kind="twin_ask")) == recorded_ask


# ---------------------------------------------------------------- parsing is forgiving

@pytest.mark.parametrize("ask", [
    "please ask", {"question": "Kids?"}, {"question": "Kids?", "chips": ["Yes"]},
    {"question": "", "chips": ["a", "b"]}, {"question": "Kids?", "chips": "yes,no"},
])
def test_a_malformed_ask_is_dropped_and_the_turn_kept(ask):
    raw = json.dumps({"internal_thought": "hm", "speech": "Hi!", "ask_human": ask,
                      "read_on_partner": 42})
    out = parse_reply(raw, TurnOutput)
    assert out.speech == "Hi!" and out.ask_human is None and out.read_on_partner == ""


def test_long_fields_are_cut_and_chips_deduplicated():
    out = TurnOutput.model_validate({
        "internal_thought": "x", "speech": "y", "read_on_partner": "word " * 40,
        "ask_human": {"about": "a " * 30, "question": "q?", "chips": ["Yes", "yes", " No ", "Maybe", "Later"]}})
    assert len(out.read_on_partner.split()) == 20 and out.read_on_partner.endswith("...")
    assert len(out.ask_human.about.split()) == 12
    assert out.ask_human.chips == ["Yes", "No", "Maybe"]


# ---------------------------------------------------------------- learning persists

def test_learned_items_reach_the_twin_prompt_and_stay_bounded():
    maya = CAST["maya"]
    state = state_from_persona(maya)
    for i in range(MAX_LEARNED + 3):
        remember_learned(state, Learned(question=f"q{i}?", answer=f"a{i}", kind="twin_ask"))
    twin = twin_from_traits(state)
    assert [item.question for item in twin.learned] == [f"q{i}?" for i in range(3, MAX_LEARNED + 3)]
    text = twin_system_prompt(maya.model_copy(update={"twin": twin}), partner_name="Leo")
    assert "Things Maya told your companion recently" in text
    assert 'asked "q14?": "a14"' in text and 'asked "q6?"' not in text   # only the last 8
    assert "Things Maya told" not in twin_system_prompt(maya, partner_name="Leo")


def test_a_demo_humans_answers_are_never_stored_on_the_shared_twin(monkeypatch, tmp_path):
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "api.db"))
    with TestClient(app) as client:
        hub = DateHub(init_db(tmp_path / "hub.db"), AskingLLM(ask_on={9}),
                      on_event=app.state.dates.on_event)

        async def run():
            hub.start("d1", CAST["maya"], CAST["leo"], 94.0)
            async for event in hub.follow(["d1"]):
                if event.type in ("pause", "photo_gate"):
                    await asyncio.sleep(0)
                    answer = "Someday, yes" if event.payload.get("kind") == "twin_ask" else ""
                    while not hub.answer("d1", answer, timed_out=not answer):
                        await asyncio.sleep(0.01)
        asyncio.run(run())

        # Every visitor shares Maya: one judge's answer must not show up for the next one.
        assert client.get("/api/twin/maya").json()["learned"] == []
        assert app.state.personas["maya"].twin.learned == []
        assert "Someday, yes" not in twin_system_prompt(app.state.personas["maya"], "Pranav")


def test_a_signed_up_users_learned_items_are_saved_with_their_twin(monkeypatch, tmp_path):
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "api.db"))
    from app import accounts, main
    saved = []
    monkeypatch.setattr(accounts, "store_twin", lambda app_, persona, twin: saved.append(twin))
    with TestClient(app):
        user = CAST["maya"].model_copy(update={"id": "u-test", "role": "user"})
        app.state.personas["u-test"] = user
        live = types.SimpleNamespace(human_id="u-test")
        event = types.SimpleNamespace(type="learned", payload={
            "question": "Kids?", "answer": "Someday", "kind": "twin_ask"})
        main.keep_learned(event, live)
    assert saved and saved[0].learned[-1].answer == "Someday"


# ---------------------------------------------------------------- privacy and the vote

def test_ask_and_read_are_masked_before_a_reveal(monkeypatch, tmp_path):
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "api.db"))
    with TestClient(app):
        app.state.date_masks["d-mask"] = Mask("leo", "Leo", "Match A", "m-1234abcd",
                                              (("Melbourne", "[their city]"),))
        turn = {"type": "turn", "date_id": "d-mask", "payload": {
            "turn": 9, "speaker": "maya", "speech": "Hm.", "private": {
                "internal_thought": "x", "read_on_partner": "Leo jokes past every problem",
                "ask_human": {"about": "whether Maya would move to Melbourne for Leo",
                              "question": "Could you see yourself in Melbourne?",
                              "chips": ["Sure", "No"]}}}}
        pause = {"type": "pause", "date_id": "d-mask", "payload": {
            "kind": "twin_ask", "turn": 9, "question": "Could you see yourself in Melbourne?",
            "chips": ["Sure", "No"], "deadline_s": 20, "about": "whether Maya likes Leo",
            "checkpoint": None}}
        raw = json.dumps([public_events(turn), public_events(pause)])
    assert not re.search(r"\bleo\b|melbourne", raw, re.IGNORECASE)
    assert "Match A" in raw and "[their city]" in raw


def test_the_vote_sees_the_twins_own_last_read_only():
    turns = [{"turn": 1, "speaker": "maya", "speech": "Hi", "private": TurnOutput(
                internal_thought="ok", speech="Hi", read_on_partner="first guess")},
             {"turn": 2, "speaker": "leo", "speech": "Yo", "private": TurnOutput(
                internal_thought="ok", speech="Yo", read_on_partner="LEO'S READ")},
             {"turn": 3, "speaker": "maya", "speech": "So", "private": TurnOutput(
                internal_thought="ok", speech="So", read_on_partner="laughs off problems")}]
    text = transcript_for(CAST["maya"], turns)
    assert text.endswith("Your last read on your date: laughs off problems")
    assert "LEO'S READ" not in text and "first guess" not in text


# ---------------------------------------------------------------- CLI and recorder

def test_cli_answers_asks_after_the_gate_value_and_auto_follows_the_persona():
    chips = ["Go with the flow", "Plan it all ahead", "Depends"]

    def run(choices):
        ask = scripted_answer(choices, CAST["maya"])
        return [asyncio.run(ask("d", "Quick one?", chips, 1)) for _ in range(2)]

    assert run(["0", "0", "0", "0", "0", "2", "0"]) == [(chips[2], "human"), (chips[0], "human")]
    assert run(["auto"]) == [(chips[1], "human")] * 2         # Maya plans: chip 1 both times
    first_cp = scripted_answer(["1", "auto"], CAST["maya"])
    assert asyncio.run(first_cp("d", CHECKPOINTS[0].question, list(CHECKPOINTS[0].chips), 1)) \
        == (CHECKPOINTS[0].chips[1], "human")


def _record_module():
    spec = importlib.util.spec_from_file_location("record_script", ROOT / "scripts" / "record.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_recorder_finds_the_finished_segment_whatever_the_asks_added():
    record = _record_module()
    recording = {"maya-leo/b00/turn-09/maya": "{}", "maya-leo/b00210/verdict": "x",
                 "maya-leo/b00210/vote/maya": "{}", "maya-leo/b00210/vote/leo": "{}"}
    assert record.finished_segment(recording, "maya-leo") == "00210"
    assert record.finished_segment({"maya-leo/b000/verdict": "x"}, "maya-leo") is None


def test_recorder_answers_checkpoints_by_path_asks_as_the_human_and_c4_not_at_all():
    record = _record_module()
    ask = record.path_answers(CAST["maya"], "021")
    c2 = CHECKPOINTS[1]
    assert asyncio.run(ask("d", c2.question, list(c2.chips), 1)) == (c2.chips[2], "human")
    assert asyncio.run(ask("d", CHECKPOINTS[3].question, list(CHECKPOINTS[3].chips), 1)) == ("", "timeout")
    assert asyncio.run(ask("d", "q", list(GATE_CHIPS), 1)) == ("", "timeout")
    chips = ["Go with the flow", "Plan it all ahead"]
    assert asyncio.run(ask("d", "Quick one?", chips, 1)) == (chips[1], "human")


def test_an_ask_about_the_human_instead_of_to_them_is_dropped():
    """A live twin wrote "What would Maya casually text a friend…": the companion can't send that."""
    from app.orchestrator import DateRun
    run = DateRun.__new__(DateRun)
    run.a, run.b, run.asks = CAST["maya"], CAST["pranav"], []
    third_person = AskHuman(about="weekend plans", chips=["Hiking", "Home"],
                                 question="What would Maya casually text a friend about her weekend?")
    copied = AskHuman(about="whether Maya likes surprises", chips=["Yes", "No"],
                           question="Do you like surprises?")
    fine = AskHuman(about="whether Maya would move abroad", chips=["Yes", "No"],
                         question="Random one: could you see yourself living in another country?")
    assert run.usable_ask(third_person, CAST["maya"], 9) is None
    assert run.usable_ask(copied, CAST["maya"], 9) is None
    assert run.usable_ask(fine, CAST["maya"], 9) is fine


def test_the_invitation_speaks_to_the_human_and_its_example_is_off_topic():
    text = ask_invite(CAST["maya"], required=True)
    assert "MUST" in text and 'as \\"you\\"'.replace("\\", "") in text.replace("\\", "")
    assert "surprises" not in text and "kids soon" not in text   # nothing to copy
