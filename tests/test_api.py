"""HTTP endpoints and the date hub, end to end, with no network and no API key."""

import asyncio
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.dates import DateHub, LiveDate
from app.db import init_db, load_personas
from app.main import app
from app.models import Persona


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("MODE", raising=False)   # whatever .env says, tests run in replay mode
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "api.db"))   # never the server's DB
    with TestClient(app) as c:
        yield c


class FakeLLM:
    """Answers every schema with the same friendly reply; enough to drive a whole date."""
    mode = "replay"

    async def complete_json(self, *, call_id, system, messages, schema, **kwargs):
        return schema.model_validate({
            "internal_thought": "This is going fine.", "speech": "Ha, I like that.",
            "signal_tags": ["SHARED_LAUGH"], "vibe_delta": 0.2, "yes": True, "reason": "Fun.",
        })

    async def complete_text(self, *, call_id, system, messages, **kwargs):
        return "A warm, easy date."


# ---------------------------------------------------------------- HTTP

def test_health_reports_replay_without_a_key(client):
    assert client.get("/api/health").json() == {"ok": True, "mode": "replay"}


def test_demo_humans_show_only_the_paper_profile(client):
    people = client.get("/api/demo-humans").json()
    assert {p["id"] for p in people} == {"maya", "dev"}
    assert all("twin" not in p and "facts" not in p for p in people)


def test_twin_card_shows_the_gap_and_disputes_never_delete(client):
    card = client.get("/api/twin/maya").json()
    assert card["gaps"], "Maya says easygoing but acts like a planner"
    assert card["dealbreakers"] == ["Smoking", "Not wanting anything long-term"]

    disputed = client.post("/api/twin/maya/dispute", json={"trait": "planner"}).json()
    assert disputed["trait"]["status"] == "disputed"
    traits = {t["name"]: t for t in client.get("/api/twin/maya").json()["twin"]["traits"]}
    assert traits["planner"]["status"] == "disputed"            # still there, only flagged


def test_unknown_things_are_404s(client):
    assert client.get("/api/twin/nobody").status_code == 404
    assert client.post("/api/twin/maya/dispute", json={"trait": "nope"}).status_code == 404
    assert client.get("/api/onboarding/nobody/stream").status_code == 404
    assert client.get("/api/onboarding/..%2F.env/stream").status_code == 404
    assert client.post("/api/relay/nope/answer", json={"answer": "x"}).status_code == 404
    assert client.get("/api/dates/stream", params={"ids": "nope"}).status_code == 404


def test_matches_mark_the_picks_without_identifying_anyone(client):
    matches = client.get("/api/matches/maya").json()
    picks = {c["pick"]: c["name"] for c in matches if c["pick"]}
    assert picks == {"paper": "Match A", "twin": "Match C"}
    raw = json.dumps(matches).lower()
    for secret in ("leo", "pranav", "sam", "melbourne", "photographer", "smoking"):
        assert not re.search(rf"\b{secret}\b", raw), secret   # no name, id, city, job or private fact
    blocked = next(c for c in matches if c["status"] == "blocked_handshake")
    assert blocked["reason"] == "Didn't pass your dealbreaker check"


def test_companion_chat_needs_live_mode(client):
    response = client.post("/api/companion/maya/chat", json={"text": "hi"})
    assert response.status_code == 409


def test_onboarding_stream_replays_until_done(client):
    with client.stream("GET", "/api/onboarding/maya/stream") as response:
        steps = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data:")]
    assert steps[0]["type"] == "message" and steps[-1]["type"] == "done"


def test_bad_request_bodies_are_rejected_not_crashed(client):
    assert client.post("/api/dates", json={}).status_code == 422
    assert client.post("/api/dates", json={"persona_id": "nobody"}).status_code == 404


# ---------------------------------------------------------------- the date hub

def personas():
    return {p["id"]: Persona(**p) for p in load_personas()}


async def run_one_date(tmp_path, answer: str | None):
    """Run Maya and Leo's date; answer the relay with `answer` (None = let the UI time out)."""
    db = init_db(tmp_path / "hub.db")
    hub = DateHub(db, FakeLLM())
    people = personas()
    hub.start("d1", people["maya"], people["leo"], 94.0)

    events = []
    async for event in hub.follow(["d1"]):
        events.append(event)
        if event.type == "pause":
            await asyncio.sleep(0)                  # let the orchestrator start waiting
            while not hub.answer("d1", answer or "", timed_out=answer is None):
                await asyncio.sleep(0.01)
    return db, events


def test_a_full_date_streams_saves_and_resumes_on_the_human_answer(tmp_path):
    db, events = asyncio.run(run_one_date(tmp_path, "Ask them to fix it, politely"))
    kinds = [e.type for e in events]

    assert kinds.count("turn") == 12
    assert kinds.index("pause") < kinds.index("resume")
    resume = next(e for e in events if e.type == "resume")
    assert resume.payload["source"] == "human"
    assert kinds[-1] == "status" and events[-1].payload["state"] == "done"
    assert "verdict" in kinds

    assert db.execute("SELECT COUNT(*) FROM date_turns").fetchone()[0] == 12
    assert db.execute("SELECT answer FROM checkpoints").fetchone()[0] == "Ask them to fix it, politely"
    assert db.execute("SELECT status FROM date_sessions").fetchone()[0] == "done"


def test_a_ui_timeout_falls_back_to_the_persona(tmp_path):
    _, events = asyncio.run(run_one_date(tmp_path, None))
    resume = next(e for e in events if e.type == "resume")
    assert resume.payload["source"] == "timeout"


def test_answer_is_refused_when_nothing_is_waiting(tmp_path):
    hub = DateHub(init_db(tmp_path / "hub.db"), FakeLLM())
    hub.dates["idle"] = LiveDate()
    assert hub.answer("idle", "hello") is False
