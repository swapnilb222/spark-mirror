"""Dates in flight: runs them in the background, keeps their events, saves them, and delivers the
human's answer at each of the four checkpoints (one pause at a time per date).

Every event a date emits is kept in memory, so a browser that connects late (or reconnects)
replays the date from the start, and saved to SQLite, so a paused date's checkpoint is real
state rather than something that only lives in a browser tab.
"""

import asyncio
import json
import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone

from app.llm import LLM
from app.models import DateEvent, Persona
from app.orchestrator import run_date

log = logging.getLogger(__name__)

# The browser shows the relay countdown and posts `timeout` when it runs out, because the UI paces
# replayed events: the server reaches the pause long before the judge sees it. This server-side
# limit only stops a date from waiting forever on a closed tab.
ABANDONED_RELAY_S = 120.0


class LiveDate:
    def __init__(self) -> None:
        self.events: list[DateEvent] = []
        self.changed = asyncio.Condition()
        self.done = False
        self.pending_answer: asyncio.Future | None = None
        self.partner_id: str | None = None   # whose photo the gate shows (server-side only)
        self.human_id: str | None = None     # whose companion keeps what this date learned
        self.gate_open = False               # between photo_gate and photo_answer
        self.revealed = False                # the verdict unlocked the intro


class DateHub:
    def __init__(self, db: sqlite3.Connection, llm: LLM,
                 on_event: Callable[[DateEvent, LiveDate], None] | None = None) -> None:
        """`on_event` sees every event as it is emitted (app/main.py keeps `learned` answers
        with it); a failure there is logged and never stops the date."""
        self.db, self.llm = db, llm
        self.on_event = on_event
        self.dates: dict[str, LiveDate] = {}
        self.tasks: set[asyncio.Task] = set()

    def exists(self, date_id: str) -> bool:
        return date_id in self.dates

    # ------------------------------------------------------------ running

    def start(self, date_id: str, a: Persona, b: Persona, paper_score: float | None) -> str:
        self.db.execute(
            "INSERT INTO date_sessions (id, persona_a, persona_b, status, mode, paper_score)"
            " VALUES (?, ?, ?, 'running', ?, ?)",
            (date_id, a.id, b.id, self.llm.mode, paper_score))
        self.db.commit()
        self.dates[date_id] = LiveDate()
        self.dates[date_id].partner_id = b.id
        self.dates[date_id].human_id = a.id
        task = asyncio.create_task(self._run(date_id, a, b, paper_score))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)   # keep a reference until it finishes
        return date_id

    async def _run(self, date_id: str, a: Persona, b: Persona, paper_score: float | None) -> None:
        try:
            await run_date(date_id, a, b, self.llm, self._emit, self._ask_human,
                           paper_score=paper_score)
        finally:
            await self._mark_done(date_id)            # even if the date crashed: never hang a stream

    async def _emit(self, event: DateEvent) -> None:
        self._save(event)
        live = self.dates[event.date_id]
        if event.type in ("pause", "photo_gate") and live.pending_answer is None:
            # Open the answer slot before anyone can see the pause: a fast client must never
            # get a 409 for answering a question it has already been shown.
            live.pending_answer = asyncio.get_running_loop().create_future()
        if event.type == "photo_gate":
            live.gate_open = True
        elif event.type == "photo_answer":
            live.gate_open = False
        elif event.type == "verdict":
            live.revealed = bool(event.payload.get("intro_unlocked"))
        if self.on_event:
            try:
                self.on_event(event, live)
            except Exception:
                log.exception("on_event failed for %s %s", event.date_id, event.type)
        async with live.changed:
            live.events.append(event)
            live.changed.notify_all()

    async def _mark_done(self, date_id: str) -> None:
        live = self.dates[date_id]
        async with live.changed:
            live.done = True
            live.changed.notify_all()

    async def shutdown(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def photo_visible(self, date_id: str) -> bool:
        """The partner's photo may be served only while the gate is open or after a reveal."""
        live = self.dates.get(date_id)
        return bool(live and live.partner_id and (live.gate_open or live.revealed))

    # ------------------------------------------------------------ the relay

    async def _ask_human(self, date_id: str, question: str, chips: list[str],
                         timeout_s: float) -> tuple[str, str]:
        live = self.dates[date_id]
        if live.pending_answer is None or live.pending_answer.done():
            live.pending_answer = asyncio.get_running_loop().create_future()
        try:
            answer, timed_out = await asyncio.wait_for(live.pending_answer, ABANDONED_RELAY_S)
        except asyncio.TimeoutError:
            return "", "timeout"
        finally:
            live.pending_answer = None
        return ("", "timeout") if timed_out else (answer, "human")

    def answer(self, date_id: str, answer: str, timed_out: bool = False) -> bool:
        """Deliver the human's answer (or the UI's timeout). False if nothing is waiting."""
        pending = self.dates[date_id].pending_answer
        if pending is None or pending.done():
            return False
        pending.set_result((answer.strip()[:500], timed_out))
        return True

    # ------------------------------------------------------------ streaming

    async def follow(self, date_ids: list[str]) -> AsyncIterator[DateEvent]:
        """All events of the given dates, from the start, interleaved as they happen."""
        queue: asyncio.Queue[DateEvent | None] = asyncio.Queue()
        pumps = [asyncio.create_task(self._pump(i, queue)) for i in date_ids]
        try:
            remaining = len(pumps)
            while remaining:
                event = await queue.get()
                if event is None:
                    remaining -= 1
                else:
                    yield event
        finally:
            for pump in pumps:
                pump.cancel()

    async def _pump(self, date_id: str, queue: asyncio.Queue) -> None:
        live, sent = self.dates[date_id], 0
        while True:
            async with live.changed:
                await live.changed.wait_for(lambda: len(live.events) > sent or live.done)
                new, finished = live.events[sent:], live.done
            sent += len(new)
            for event in new:
                await queue.put(event)
            if finished and sent == len(live.events):
                await queue.put(None)
                return

    # ------------------------------------------------------------ persistence

    def _save(self, event: DateEvent) -> None:
        p, date_id = event.payload, event.date_id
        if event.type == "status":
            self.db.execute("UPDATE date_sessions SET status = ? WHERE id = ?",
                            (p["state"], date_id))
        elif event.type == "turn":
            self.db.execute(
                "INSERT OR REPLACE INTO date_turns (session_id, turn, speaker, speech, private)"
                " VALUES (?, ?, ?, ?, ?)",
                (date_id, p["turn"], p["speaker"], p["speech"], json.dumps(p["private"])))
        elif event.type == "pause":
            deadline = datetime.now(timezone.utc) + timedelta(seconds=p["deadline_s"])
            self.db.execute(
                "INSERT OR REPLACE INTO checkpoints (session_id, turn, question, chips, deadline)"
                " VALUES (?, ?, ?, ?, ?)",
                (date_id, p["turn"], p["question"], json.dumps(p["chips"]), deadline.isoformat()))
        elif event.type == "resume":
            # One row per date, replaced at each pause: it holds the checkpoint in progress.
            self.db.execute("UPDATE checkpoints SET answer = ? WHERE session_id = ?",
                            (p["answer"], date_id))
        elif event.type == "verdict":
            self.db.execute(
                "UPDATE date_sessions SET chemistry_score = ?, verdict = ? WHERE id = ?",
                (p["chemistry_score"], json.dumps(p), date_id))
        else:
            return
        self.db.commit()
