"""The photo gate: after a mutual twin yes, both humans see a photo (no name) and each answers.

Only a mutual yes reveals anyone; no answer in time is a no. No LLM call is added anywhere.
"""

import asyncio
import json
import re
import sys
import types

import pytest
from fastapi.testclient import TestClient

from app.cli import parse_answers, scripted_answer
from app.dates import LiveDate
from app.db import load_personas
from app.main import app, public_events
from app.models import DateEvent, Persona, TurnOutput, Verdict, Vote
from app.orchestrator import run_date
from app.photo_gate import (GATE_CHIPS, GATE_QUESTION, apply_gate, human_record, is_met,
                            persona_record)
from app.privacy import Mask

CAST = {p["id"]: Persona(**p) for p in load_personas()}
MAYA, PRANAV = CAST["maya"], CAST["pranav"]
YES, NO = GATE_CHIPS


class FakeLLM:
    mode = "replay"

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        return schema(internal_thought="fine", speech=f"line for {call_id}",
                      signal_tags=[], vibe_delta=0.1)

    async def complete_text(self, *, call_id, system, messages, **kwargs):
        return "text"


@pytest.fixture
def evaluator(monkeypatch):
    """A stand-in evaluator; `fake.intro` decides whether the date is intro-eligible."""
    fake = types.ModuleType("app.evaluator")
    fake.intro = True
    fake.running_chemistry = lambda outputs: 50.0 + len(outputs)

    async def evaluate(a, b, turns, llm, call_prefix, checkpoints=None):
        votes = [Vote(persona_id=p.id, yes=fake.intro, reason=f"{p.name}'s twin liked it")
                 for p in (a, b)]
        summary = "A warm date. Intro unlocked." if fake.intro else "A flat date. No intro this time."
        return Verdict(paper_score=59, chemistry_score=78, clash_type=None, summary=summary,
                       evidence=[], votes=votes, intro_unlocked=fake.intro)

    fake.evaluate = evaluate
    monkeypatch.setitem(sys.modules, "app.evaluator", fake)
    return fake


def run(ask_human=None, partner=PRANAV):
    events: list[DateEvent] = []

    async def emit(event):
        events.append(event)

    async def default(date_id, question, chips, timeout_s):
        return chips[0], "human"

    verdict = asyncio.run(run_date("maya-d1", MAYA, partner, FakeLLM(), emit, ask_human or default))
    return verdict, events


def gate_answer(chip_index=None, source="human"):
    """Checkpoints get chip 0; the photo gate gets chip `chip_index` (None = timeout)."""
    async def ask_human(date_id, question, chips, timeout_s):
        if tuple(chips) == GATE_CHIPS:
            return ("", "timeout") if chip_index is None else (chips[chip_index], source)
        return chips[0], "human"
    return ask_human


def kinds(events):
    return [e.type for e in events]


def payloads(events, kind):
    return [e.payload for e in events if e.type == kind]


# ---------------------------------------------------------------- the engine

def test_a_mutual_yes_shows_the_gate_then_the_verdict_then_unlocks(evaluator):
    verdict, events = run(gate_answer(0))
    tail = kinds(events)[kinds(events).index("vote"):]
    assert tail == ["vote", "vote", "photo_gate", "status", "photo_answer", "status", "verdict",
                    "status"]
    assert verdict.intro_unlocked
    assert verdict.summary == "A warm date. Intro unlocked."      # unchanged on a yes
    [answer] = payloads(events, "photo_answer")
    assert answer["met"] is True
    assert [(a["side"], a["chip"], a["source"]) for a in answer["answers"]] == [
        ("a", 0, "human"), ("b", 0, "persona")]
    states = [p["state"] for p in payloads(events, "status")]
    assert states[-3:] == ["awaiting_human", "running", "done"]


def test_gate_payload_has_what_the_human_needs_and_no_partner_identity(evaluator):
    _, events = run(gate_answer(0))
    [gate] = payloads(events, "photo_gate")
    assert gate["question"] == GATE_QUESTION and gate["chips"] == list(GATE_CHIPS)
    assert gate["deadline_s"] == 45
    assert gate["photo_url"] == "/api/dates/maya-d1/photo"
    assert gate["chemistry"] == 78 and gate["paper_score"] == 59
    assert gate["your_twin_reason"] == "Maya's twin liked it"      # A's own vote, not B's
    assert "Intro unlocked" not in gate["summary"]                 # not decided yet
    assert "pranav" not in gate["photo_url"].lower()


def test_a_no_withdraws_the_intro_and_the_summary_says_why(evaluator):
    verdict, events = run(gate_answer(1))
    assert not verdict.intro_unlocked
    assert verdict.summary == "A warm date. Maya passed after seeing their photo, so nothing was shared."
    [answer] = payloads(events, "photo_answer")
    assert answer["met"] is False and answer["answers"][0]["chip"] == 1
    [final] = payloads(events, "verdict")
    assert final["intro_unlocked"] is False


def test_no_answer_at_the_gate_is_a_no(evaluator):
    verdict, events = run(gate_answer(None))
    assert not verdict.intro_unlocked
    assert verdict.summary.endswith("Maya didn't answer the photo check, so nothing was shared.")
    [answer] = payloads(events, "photo_answer")
    assert answer["answers"][0]["source"] == "timeout" and answer["answers"][0]["chip"] == 1


def test_a_relay_that_breaks_at_the_gate_is_a_no(evaluator):
    async def broken_at_gate(date_id, question, chips, timeout_s):
        if tuple(chips) == GATE_CHIPS:
            raise RuntimeError("socket closed")
        return chips[0], "human"
    verdict, _ = run(broken_at_gate)
    assert not verdict.intro_unlocked


def test_an_ineligible_date_has_no_gate(evaluator):
    evaluator.intro = False
    verdict, events = run()
    assert "photo_gate" not in kinds(events) and "photo_answer" not in kinds(events)
    tail = kinds(events)[kinds(events).index("vote"):]
    assert tail == ["vote", "vote", "verdict", "status"]
    assert verdict.summary == "A flat date. No intro this time."   # untouched


def test_the_gate_adds_no_llm_call(evaluator):
    calls = []

    class Counting(FakeLLM):
        async def complete_json(self, *, call_id, **kwargs):
            calls.append(call_id)
            return await super().complete_json(call_id=call_id, **kwargs)

    async def emit(event):
        pass

    async def ask(date_id, question, chips, timeout_s):
        return chips[0], "human"

    asyncio.run(run_date("d", MAYA, PRANAV, Counting(), emit, ask))
    assert len(calls) == 18 and not any("photo" in c for c in calls)   # turns only (fake evaluator)


# ---------------------------------------------------------------- the answers

@pytest.mark.parametrize("answer,source,chip", [
    (YES, "human", 0), ("  yes, i'd like to meet ", "human", 0),
    (NO, "human", 1), ("yes", "human", 1), ("", "human", 1), (YES, "timeout", 1), ("", "timeout", 1),
])
def test_only_the_exact_first_chip_is_a_yes(answer, source, chip):
    record = human_record(MAYA, answer, source)
    assert record["chip"] == chip
    assert record["answer"] in GATE_CHIPS and record["side"] == "a"


def test_the_seeded_match_says_yes_from_its_persona():
    record = persona_record(PRANAV)
    assert (record["side"], record["chip"], record["source"]) == ("b", 0, "persona")
    assert is_met([human_record(MAYA, YES, "human"), record])
    assert not is_met([human_record(MAYA, NO, "human"), record])
    assert not is_met([])


def test_apply_gate_handles_a_summary_without_the_intro_line():
    verdict = Verdict(paper_score=1, chemistry_score=2, clash_type=None, summary="Plain.",
                      evidence=[], votes=[], intro_unlocked=True)
    out = apply_gate(verdict, MAYA, PRANAV, [human_record(MAYA, NO, "human"), persona_record(PRANAV)])
    assert out.summary == "Plain. Maya passed after seeing their photo, so nothing was shared."
    assert verdict.intro_unlocked                  # the input is not mutated


# ---------------------------------------------------------------- privacy on the wire

MASK = Mask("pranav", "Pranav", "Match A", "m-1234abcd", (("Bengaluru", "[their city]"),))


def wire(events):
    app.state.date_masks["maya-d1"] = MASK
    out = [p for e in events for p in public_events(e.model_dump())]
    app.state.date_masks.pop("maya-d1")
    return out


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "gate.db"))
    with TestClient(app) as c:
        yield c


def test_no_event_names_the_partner_before_the_reveal(evaluator, client):
    _, events = run(gate_answer(1))                # a no: nobody is ever revealed
    public = wire(events)
    assert "reveal" not in [e["type"] for e in public]
    raw = json.dumps(public).lower()
    assert not re.search(r"\bpranav\b", raw)
    gate = next(e for e in public if e["type"] == "photo_gate")["payload"]
    assert "Match A" in gate["your_twin_reason"] or "Maya" in gate["your_twin_reason"]
    answers = next(e for e in public if e["type"] == "photo_answer")["payload"]["answers"]
    assert answers[1]["persona_id"] == "m-1234abcd"


def test_a_yes_reveals_after_the_verdict_with_a_photo_url(evaluator, client):
    _, events = run(gate_answer(0))
    public = wire(events)
    order = [e["type"] for e in public]
    assert order.index("photo_answer") < order.index("verdict") < order.index("reveal")
    reveal = public[order.index("reveal")]["payload"]
    assert reveal["name"] == "Pranav" and reveal["photo_url"] == "/api/dates/maya-d1/photo"
    before = json.dumps(public[:order.index("reveal")]).lower()
    assert not re.search(r"\bpranav\b", before)


# ---------------------------------------------------------------- the photo route

def open_date(date_id="maya-d1", **state):
    live = LiveDate()
    live.partner_id = "pranav"
    for key, value in state.items():
        setattr(live, key, value)
    app.state.dates.dates[date_id] = live
    return date_id


def test_photo_is_404_before_the_gate_and_for_unknown_dates(client):
    assert client.get("/api/dates/nope/photo").status_code == 404
    open_date()
    assert client.get("/api/dates/maya-d1/photo").status_code == 404


def test_photo_is_served_while_the_gate_is_open_without_caching(client):
    open_date(gate_open=True)
    response = client.get("/api/dates/maya-d1/photo")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.headers["cache-control"] == "no-store"
    assert response.content.startswith(b"<svg") or b"<svg" in response.content


def test_photo_closes_after_a_no_and_stays_open_after_a_reveal(client):
    open_date(gate_open=False, revealed=False)
    assert client.get("/api/dates/maya-d1/photo").status_code == 404
    open_date(gate_open=False, revealed=True)
    assert client.get("/api/dates/maya-d1/photo").status_code == 200


def test_hub_tracks_the_gate_state_from_the_events(client):
    hub = app.state.dates
    open_date()

    def send(kind, payload=None):
        asyncio.run(hub._emit(DateEvent(type=kind, date_id="maya-d1", payload=payload or {})))

    assert not hub.photo_visible("maya-d1")
    send("photo_gate")
    assert hub.photo_visible("maya-d1") and hub.dates["maya-d1"].pending_answer is not None
    send("photo_answer")
    assert not hub.photo_visible("maya-d1")
    send("verdict", {"intro_unlocked": False, "chemistry_score": 1})
    assert not hub.photo_visible("maya-d1")
    send("verdict", {"intro_unlocked": True, "chemistry_score": 1})
    assert hub.photo_visible("maya-d1")


# ---------------------------------------------------------------- the CLI

def test_cli_takes_a_fifth_answer_for_the_gate():
    assert parse_answers("0,0,0,0,1") == ["0", "0", "0", "0", "1"]
    assert parse_answers("0,0,0,0,1,2,auto")[5:] == ["2", "auto"]     # 6th+: the twin's asks
    with pytest.raises(Exception):
        parse_answers("0,0,0,0,0,0,0,0")


def test_cli_gate_answers():
    chips = list(GATE_CHIPS)

    def at_gate(choices):
        ask = scripted_answer(choices)
        for _ in range(4):
            asyncio.run(ask("d", "q", ["a", "b", "c"], 1))
        return asyncio.run(ask("d", GATE_QUESTION, chips, 1))

    assert at_gate(["0"]) == (YES, "human")
    assert at_gate(["0", "0", "0", "0", "1"]) == (NO, "human")
    assert at_gate(["2"]) == (NO, "human")                 # a 2 can't index two chips
    assert at_gate(["auto"]) == (YES, "human")             # the CLI's auto means yes at the gate
