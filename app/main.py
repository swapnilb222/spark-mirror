"""FastAPI entry point. Run with:  uvicorn app.main:app --reload

Wires the modules to the HTTP API described in CLAUDE.md > Contracts. The modules hold the logic;
this file only translates between HTTP and them, and keeps per-process state (dates in flight,
companion states).
"""

import asyncio
import copy
import json
import mimetypes
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import accounts
from app.companion import (CompanionState, build_twin, companion_reply, dispute_trait,
                           load_onboarding, paper_twin_gaps, remember_learned, state_from_persona)
from app.db import db_path, init_db, load_personas, user_personas
from app.privacy import masks_for, public_candidate, reveal_payload
from app.dates import DateHub, LiveDate
from app.llm import get_llm
from app.matcher import pick_dates, rank_matches
from app.photo_gate import photo_url
from app.models import DateEvent, Learned, Persona

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# Pause between onboarding steps so the replay reads like a chat. The UI paces dates itself
# (speed control), but onboarding is short enough that a fixed server pace keeps the UI simple.
ONBOARDING_STEP_DELAY_S = 0.05


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = init_db(db_path())
    app.state.llm = get_llm()
    app.state.personas = {p["id"]: Persona(**p)
                          for p in [*load_personas(), *user_personas(app.state.db)]}
    app.state.companions: dict[str, CompanionState] = {}
    app.state.dates = DateHub(app.state.db, app.state.llm, on_event=keep_learned)
    app.state.date_masks = {}          # date_id -> privacy.Mask for the partner (app/privacy.py)
    accounts.init_accounts(app)
    yield
    await app.state.dates.shutdown()
    app.state.db.close()


app = FastAPI(title="Spark Mirror", lifespan=lifespan)
app.include_router(accounts.router)


# ---------------------------------------------------------------- helpers

def persona_or_404(persona_id: str) -> Persona:
    persona = app.state.personas.get(persona_id)
    if persona is None:
        raise HTTPException(404, f"Unknown person: {persona_id}")
    return persona


def companion_for(persona: Persona) -> CompanionState:
    """One companion state per person, seeded from the demo human's twin so disputes stick."""
    states = app.state.companions
    if persona.id not in states:
        states[persona.id] = state_from_persona(persona)
    return states[persona.id]


def current_twin(persona: Persona):
    """The persona's twin, with trait statuses (disputed or not) and what it has learned taken
    from the companion."""
    state = companion_for(persona)
    return persona.twin.model_copy(update={"traits": state.traits, "learned": state.learned})


def keep_learned(event: DateEvent, live: LiveDate) -> None:
    """A signed-up user answered a check-in or their twin's question: the companion keeps it, and
    so does the twin (saved), so their next date's twin knows it. Demo humans are shared by every
    visitor, so their answers are never stored: one judge must not see another's on Maya's card
    (the page lists them from the live `learned` events instead)."""
    if event.type != "learned":
        return
    persona = app.state.personas.get(live.human_id)
    if persona is None or persona.role != "user":
        return
    item = Learned(**event.payload, at=date.today().isoformat())
    kept = remember_learned(companion_for(persona), item)
    accounts.store_twin(app, persona, persona.twin.model_copy(update={"learned": list(kept)}))


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


# ---------------------------------------------------------------- landing + onboarding

@app.get("/api/health")
def health():
    return {"ok": True, "mode": app.state.llm.mode}


@app.get("/api/demo-humans")
def demo_humans():
    """The people a judge can pick on the landing page. Only their paper profile is shown."""
    return [
        {"id": p.id, "name": p.name, "age": p.age, "job": p.job, "city": p.city,
         "paper": p.paper.model_dump()}
        for p in app.state.personas.values() if p.role == "demo_human"
    ]


@app.get("/api/onboarding/{persona_id}/stream")
async def onboarding_stream(persona_id: str):
    try:
        steps = load_onboarding(persona_id)
    except FileNotFoundError:
        raise HTTPException(404, f"No onboarding replay for {persona_id}")

    async def events():
        for step in steps:
            yield sse(step)
            await asyncio.sleep(ONBOARDING_STEP_DELAY_S)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@app.post("/api/companion/{persona_id}/chat", dependencies=[Depends(accounts.require_owner)])
async def companion_chat(persona_id: str, body: ChatIn):
    if app.state.llm.mode != "live":
        raise HTTPException(409, "Chatting with the companion needs live mode (an API key). "
                                 "In replay mode, pick a demo human instead.")
    state = companion_for(persona_or_404(persona_id))
    reply = await companion_reply(state, body.text, app.state.llm)
    return reply.model_dump()


# ---------------------------------------------------------------- twin

class DisputeIn(BaseModel):
    trait: str = Field(min_length=1, max_length=200)


@app.get("/api/twin/{persona_id}", dependencies=[Depends(accounts.require_owner)])
def twin(persona_id: str):
    persona = persona_or_404(persona_id)
    current = current_twin(persona)
    return {"paper": persona.paper.model_dump(), "twin": current.model_dump(),
            "dealbreakers": [d.label for d in persona.dealbreakers],
            "gaps": paper_twin_gaps(persona.paper, current),
            "learned": [item.model_dump() for item in reversed(current.learned)]}   # newest first


@app.post("/api/twin/{persona_id}/dispute", dependencies=[Depends(accounts.require_owner)])
def dispute(persona_id: str, body: DisputeIn):
    state = companion_for(persona_or_404(persona_id))
    try:
        trait = dispute_trait(state, body.trait)
    except KeyError:
        raise HTTPException(404, f"No trait called {body.trait!r}")
    return {"trait": trait.model_dump()}


@app.post("/api/twin/{persona_id}/build", dependencies=[Depends(accounts.require_owner)])
async def build(persona_id: str):
    """Live mode: rebuild the twin from what the companion has learned so far."""
    persona = persona_or_404(persona_id)
    state = companion_for(persona)
    built = await build_twin(state, app.state.llm if app.state.llm.mode == "live" else None)
    if persona.role == "user":                    # a real user's twin is kept, so dates can use it
        accounts.store_twin(app, persona, built)
    return {"twin": built.model_dump()}


# ---------------------------------------------------------------- matching + dates

def pool() -> list[Persona]:
    """Who anyone can be matched with: the seeded matches only. Users never see each other here."""
    return [p for p in app.state.personas.values() if p.role == "match"]


@app.get("/api/matches/{persona_id}", dependencies=[Depends(accounts.require_owner)])
def matches(persona_id: str):
    human = persona_or_404(persona_id)
    candidates = rank_matches(human, pool())
    try:
        pick_dates(candidates)                    # marks the paper's and the twin's pick
    except ValueError:
        pass                                      # nobody eligible: the list says why
    # Before a mutual yes nobody is identified: aliases only (app/privacy.py).
    masks = masks_for(human, candidates)
    return [public_candidate(c, masks[c.persona_id]) for c in candidates]


class DatesIn(BaseModel):
    persona_id: str


@app.post("/api/dates")
async def start_dates(body: DatesIn, request: Request):
    accounts.check_owner(request, body.persona_id)
    human = persona_or_404(body.persona_id)
    candidates = rank_matches(human, pool())
    try:
        paper_pick, twin_pick = pick_dates(candidates)
    except ValueError:
        raise HTTPException(409, "No eligible matches for this person yet.")

    by_id = {c.persona_id: c for c in candidates}
    masks = masks_for(human, candidates)
    # Only one eligible match means both picks are the same person: run one date, not two.
    picks = [paper_pick] if paper_pick == twin_pick else [paper_pick, twin_pick]
    date_ids = []
    for pid in picks:
        # The id goes to the browser, so it must not name the partner.
        date_id = f"{human.id}-{uuid.uuid4().hex[:10]}"
        app.state.date_masks[date_id] = masks[pid]
        app.state.dates.start(date_id, human, app.state.personas[pid], by_id[pid].paper_score)
        date_ids.append(date_id)
    return {"date_ids": date_ids}


@app.get("/api/dates/stream")
async def dates_stream(ids: str):
    date_ids = [i for i in ids.split(",") if i]
    if not date_ids or any(not app.state.dates.exists(i) for i in date_ids):
        raise HTTPException(404, "Unknown date id")

    async def events():
        async for event in app.state.dates.follow(date_ids):
            for public in public_events(event.model_dump()):
                yield sse(public)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


def hide_partner_secrets(event: dict, partner_id: str) -> dict:
    """What masking a name can't fix: the partner's dealbreakers and the lines a guardrail
    blocked (by definition the identifying ones) never reach the human's browser."""
    event = copy.deepcopy(event)
    kind, payload = event["type"], event["payload"]
    if kind == "turn" and payload.get("speaker") == partner_id:
        payload.get("private", {})["dealbreaker_touched"] = None
    elif kind == "guardrail" and payload.get("speaker") == partner_id:
        payload["original"] = "(hidden: it identified them)"
    elif kind == "handshake":
        payload["failed_on"] = None
        for ex in payload.get("exchanges", []):
            if ex.get("asker") == partner_id:
                ex["question"] = "One of their dealbreakers"
    elif kind == "status" and str(payload.get("reason", "")).startswith("Handshake failed"):
        payload["reason"] = "Didn't pass the dealbreaker check"
    return event


def public_events(event: dict) -> list[dict]:
    """A date event as the human may see it: the partner masked, revealed only on a mutual yes."""
    mask = app.state.date_masks.get(event["date_id"])
    if mask is None:                              # not a browser-started date (tests, CLI)
        return [event]
    public = mask.apply(hide_partner_secrets(event, mask.real_id))
    if public["type"] == "status" and "partner" in public["payload"]:
        public["payload"]["partner"] = {"id": mask.anon_id, "name": mask.alias, "city": None}
    events = [public]
    # The verdict only says intro_unlocked after the photo gate passed (a no there withdraws it).
    if event["type"] == "verdict" and event["payload"].get("intro_unlocked"):
        reveal = reveal_payload(app.state.personas[mask.real_id], mask)
        reveal["photo_url"] = photo_url(event["date_id"])
        events.append({"type": "reveal", "date_id": event["date_id"], "payload": reveal})
    return events


@app.get("/api/dates/{date_id}/photo")
def date_photo(date_id: str):
    """The partner's photo for the photo gate. No name or id in the URL, never cached, and only
    while that date's gate is open or after its reveal: a no (or a date that never reached the
    gate) gets 404."""
    hub = app.state.dates
    if not hub.photo_visible(date_id):
        raise HTTPException(404, "No photo to show for this date.")
    partner_id = hub.dates[date_id].partner_id
    path = None
    try:                                  # an uploaded photo, once accounts exist
        from app.accounts import photo_path_for_persona
        path = photo_path_for_persona(partner_id)
    except Exception:
        path = None
    if path is None:                      # the seeded cast
        path = STATIC_DIR / "avatars" / f"{partner_id}-card.svg"
    path = Path(path)
    if not path.is_file():
        raise HTTPException(404, "No photo to show for this date.")
    media_type = "image/svg+xml" if path.suffix == ".svg" else (
        mimetypes.guess_type(path.name)[0] or "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})


class AnswerIn(BaseModel):
    answer: str = ""
    timeout: bool = False      # the UI's countdown ran out: the twin falls back to its persona


@app.post("/api/relay/{date_id}/answer")
def relay_answer(date_id: str, body: AnswerIn):
    if not app.state.dates.exists(date_id):
        raise HTTPException(404, "Unknown date id")
    accepted = app.state.dates.answer(date_id, body.answer, timed_out=body.timeout)
    if not accepted:
        raise HTTPException(409, "This date is not waiting for an answer.")
    return {"ok": True}


# Mounted last so /api routes take precedence.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
