"""Date Orchestrator: plain Python, not an LLM. It sits between two isolated twins.

The twins never talk directly. Each turn the orchestrator asks one twin for a JSON reply, runs the
guardrails on its speech, and passes only the cleaned speech to the other twin. Owning control
flow in code keeps every date replayable (deterministic call ids) and testable (fake LLM).

Flow: handshake -> 12 alternating turns (A, the demo human's twin, opens) with scripted friction
at turns 3 and 6 -> a relay pause at the café mix-up where A's human answers a disguised
question -> votes + verdict from the evaluator.
"""

import asyncio
import contextlib
import importlib
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, NamedTuple

from app.guardrails import check_speech
from app.handshake import run_handshake
from app.llm import LLM, LLMError
from app.models import DateEvent, DirectorEvent, Persona, TurnOutput, Verdict
from app.prompts import (
    DATE_TURNS, DIRECTOR_SCRIPT, EXCHANGE_TAGS, RECEIVER_TAGS, RELAY_EVENT, RELAYS, Relay,
    chip_for_answer, chip_for_persona, director_event, follow_up, opening_scene, partner_utterance,
    relay_guidance, scene, stage_hint, turn_note, twin_system_prompt,
)

log = logging.getLogger(__name__)

Emit = Callable[[DateEvent], Awaitable[None]]
AskHuman = Callable[[str, str, list[str], float], Awaitable[tuple[str, str]]]

# The countdown the human sees (sent as `deadline_s`). The UI owns the visible countdown, which
# can start well after the server reached the pause (replay events are paced for the judge), so
# ask_human decides when time is up and may legitimately take much longer than this.
RELAY_TIMEOUT_S = 20.0
# Last-resort guard against a callback that never returns. It must outlast ask_human's own
# abandoned-tab guard (120 s in app/dates.py), or it would cut real answers short.
RELAY_SAFETY_MARGIN_S = 150.0


def _evaluator():
    """Imported on use, so tests can swap the evaluator through sys.modules."""
    return importlib.import_module("app.evaluator")


@dataclass
class TwinSeat:
    """One twin's private side of the table.

    Isolation lives here: `messages` holds only this twin's own past JSON replies and what it
    was told (partner speech, scenes, private notes). It never sees the partner's thoughts.
    """
    persona: Persona
    system: str
    messages: list[dict] = field(default_factory=list)
    inbox: list[str] = field(default_factory=list)

    def hear(self, text: str) -> None:
        self.inbox.append(text)

    def next_messages(self, hint: str | None = None) -> list[dict]:
        """Flush everything heard since the last turn into one user message.

        `hint` rides along on this call only and is not kept in history: the stage hint matters
        for the current turn, and keeping all six would grow every later prompt (Groq free tier
        allows 8000 tokens a minute)."""
        self.messages.append({"role": "user", "content": "\n".join(self.inbox)})
        self.inbox.clear()
        sent = list(self.messages)
        if hint:
            sent[-1] = {"role": "user", "content": f"{sent[-1]['content']}\n{hint}"}
        return sent

    def remember(self, output: TurnOutput) -> None:
        self.messages.append({"role": "assistant", "content": output.model_dump_json()})


class DateRun:
    """State of one date. `run()` drives it from handshake to verdict."""

    def __init__(self, date_id: str, a: Persona, b: Persona, llm: LLM, emit: Emit,
                 ask_human: AskHuman, paper_score: float | None, max_turns: int):
        self.date_id, self.a, self.b = date_id, a, b
        self.llm, self.emit, self.ask_human = llm, emit, ask_human
        self.paper_score = paper_score
        self.max_turns = max_turns
        self.seats = {
            a.id: TwinSeat(a, twin_system_prompt(a, partner_name=b.name)),
            b.id: TwinSeat(b, twin_system_prompt(b, partner_name=a.name)),
        }
        self.branch: int | None = None        # chip index chosen at the relay
        self.turns: list[dict] = []           # [{turn, speaker, speech, private: TurnOutput}]

    # ------------------------------------------------------------ ids and events

    def call_prefix(self) -> str:
        """`maya-leo` before the relay, `maya-leo/b1` after: each branch records separately."""
        pair = f"{self.a.id}-{self.b.id}"
        return pair if self.branch is None else f"{pair}/b{self.branch}"

    def call_id(self, turn: int, speaker: Persona) -> str:
        return f"{self.call_prefix()}/turn-{turn:02d}/{speaker.id}"

    async def send(self, type_: str, payload: dict) -> None:
        await self.emit(DateEvent(type=type_, date_id=self.date_id, payload=payload))

    async def set_status(self, state: str, **extra) -> None:
        partner = {"id": self.b.id, "name": self.b.name, "city": self.b.city}
        await self.send("status", {"state": state, "partner": partner,
                                   "paper_score": self.paper_score, **extra})

    # ------------------------------------------------------------ the date

    async def run(self) -> Verdict | None:
        await self.set_status("running")
        handshake = run_handshake(self.a, self.b)
        await self.send("handshake", handshake.model_dump())
        if not handshake.passed:
            await self.set_status("done", reason=f"Handshake failed: {handshake.failed_on}")
            return None

        self.seats[self.a.id].hear(opening_scene(self.b.name, speaks_first=True))
        self.seats[self.b.id].hear(opening_scene(self.a.name, speaks_first=False))
        for turn in range(1, self.max_turns + 1):
            speaker, listener = (self.a, self.b) if turn % 2 else (self.b, self.a)
            event = director_event(turn)
            if event:
                await self.direct(event)
            await self.take_turn(turn, speaker, listener)

        if self.max_turns < DATE_TURNS:       # a partial tuning run: no votes, no verdict
            await self.set_status("done", reason=f"Stopped after turn {self.max_turns}")
            return None
        return await self.finish()

    async def direct(self, event: DirectorEvent) -> None:
        """Friction is narrated to both twins; the café mix-up also pauses for the human."""
        await self.send("director", event.model_dump())
        for seat in self.seats.values():
            seat.hear(scene(event))
        if event.kind == RELAY_EVENT:
            await self.relay(event.turn, RELAYS[event.kind])

    async def relay(self, turn: int, relay: Relay) -> None:
        """Pause, ask A's human a disguised question, and branch on the answer.

        No answer in time means the twin falls back to its stored persona: the branch is the
        chip its stress response points at, and it gets no private note.
        """
        await self.send("pause", {"turn": turn, "question": relay.question,
                                  "chips": list(relay.chips), "deadline_s": RELAY_TIMEOUT_S})
        await self.set_status("awaiting_human")
        answer, source = await self.ask(relay)

        answered = source == "human" and bool(answer.strip())
        if answered:
            self.branch = chip_for_answer(relay, answer, self.a)
            self.seats[self.a.id].hear(relay_guidance(self.a, relay, answer))
        else:
            self.branch = chip_for_persona(relay, self.a)
            answer, source = relay.chips[self.branch], "timeout"

        await self.send("resume", {"turn": turn, "answer": answer, "source": source,
                                   "chip": self.branch})
        await self.set_status("running")

    async def ask(self, relay: Relay) -> tuple[str, str]:
        try:
            return await asyncio.wait_for(
                self.ask_human(self.date_id, relay.question, list(relay.chips), RELAY_TIMEOUT_S),
                RELAY_TIMEOUT_S + RELAY_SAFETY_MARGIN_S,
            )
        except Exception:   # a broken relay must not end the date; treat it as no answer
            log.warning("relay for %s got no answer", self.date_id, exc_info=True)
            return "", "timeout"

    async def take_turn(self, turn: int, speaker: Persona, listener: Persona) -> None:
        seat = self.seats[speaker.id]
        beat = follow_up(turn)
        if beat:
            seat.hear(beat)
        seat.hear(turn_note(turn))
        raw = await self.llm.complete_json(call_id=self.call_id(turn, speaker), system=seat.system,
                                           messages=seat.next_messages(stage_hint(turn)),
                                           schema=TurnOutput)

        speech, hits = check_speech(speaker, raw)
        output = raw.model_copy(update={"speech": speech or "...",
                                        "signal_tags": self.plausible_tags(raw, listener, turn)})
        seat.remember(output)                       # the twin remembers what was actually said
        self.seats[listener.id].hear(partner_utterance(output.speech))

        for hit in hits:
            await self.send("guardrail", hit.model_dump())
        self.turns.append({"turn": turn, "speaker": speaker.id, "speech": output.speech,
                           "private": output})
        chemistry = _evaluator().running_chemistry([t["private"] for t in self.turns])
        await self.send("turn", {"turn": turn, "speaker": speaker.id,
                                 "speaker_name": speaker.name, "speech": output.speech,
                                 "private": output.model_dump(), "chemistry": chemistry})

    def plausible_tags(self, output: TurnOutput, partner: Persona, turn: int) -> list:
        """Drop tags the twin could not honestly emit yet (docs/research.md §3b emitter rule).

        Models tag their *own* speech: on an opening line they award themselves FELT_UNDERSTOOD
        or FOLLOW_UP_QUESTION. Code can't read intent, but it can check that the thing a tag
        describes has happened:
        - receiver and exchange tags need the partner to have said something;
        - FOLLOW_UP_QUESTION needs the partner's last line to contain a question;
        - RUDE_TO_STAFF needs the partner to have spoken since the last friction event. Live, a
          twin tagged it on its own polite request before the partner had even reacted to the
          waiter, and the verdict then quoted that politeness as "rudeness to staff".
        """
        partner_lines = [t["speech"] for t in self.turns if t["speaker"] == partner.id]
        return [tag for tag in output.signal_tags
                if self._tag_is_plausible(tag, partner, turn, partner_lines)]

    def _tag_is_plausible(self, tag: str, partner: Persona, turn: int,
                          partner_lines: list[str]) -> bool:
        if tag in RECEIVER_TAGS | EXCHANGE_TAGS and not partner_lines:
            return False
        if tag == "FOLLOW_UP_QUESTION":
            return "?" in partner_lines[-1]
        if tag == "RUDE_TO_STAFF":
            last_event = max((t for t in DIRECTOR_SCRIPT if t <= turn), default=0)
            return bool(last_event) and any(t["speaker"] == partner.id and t["turn"] >= last_event
                                            for t in self.turns)
        return True

    async def finish(self) -> Verdict:
        verdict = await _evaluator().evaluate(self.a, self.b, self.turns, self.llm,
                                              self.call_prefix())
        for vote in verdict.votes:
            await self.send("vote", vote.model_dump())
        await self.send("verdict", verdict.model_dump())
        await self.set_status("done")
        return verdict


def _error_message(exc: Exception) -> str:
    # LLM errors carry a safe, useful reason (rate limited, replay miss). Anything else is a bug:
    # show only its type rather than leaking internals into the UI.
    if isinstance(exc, LLMError):
        return f"The date stopped early: {exc}"
    return f"The date stopped early ({type(exc).__name__})."


async def run_date(date_id: str, a: Persona, b: Persona, llm: LLM, emit: Emit,
                   ask_human: AskHuman, *, paper_score: float | None = None,
                   max_turns: int = DATE_TURNS) -> Verdict | None:
    """Run one date, emitting DateEvents as it goes.

    Returns the verdict, or None when the handshake blocks the date, the run is partial
    (`max_turns` < 12, for cheap prompt tuning) or something fails (an `error` event says what).
    """
    date = DateRun(date_id, a, b, llm, emit, ask_human, paper_score, max_turns)
    try:
        return await date.run()
    except Exception as exc:
        if isinstance(exc, LLMError):          # expected in live mode (quota, network): no trace
            log.warning("date %s stopped: %s", date_id, exc)
        else:
            log.exception("date %s failed", date_id)
        # The stream may itself be broken; reporting the error must never raise a second one.
        with contextlib.suppress(Exception):
            await date.send("error", {"message": _error_message(exc)})
            await date.set_status("done", reason="error")
        return None


class DateSpec(NamedTuple):
    date_id: str
    a: Persona
    b: Persona
    paper_score: float | None = None


async def run_dates_concurrently(specs: list[DateSpec], llm: LLM, emit: Emit,
                                 ask_human: AskHuman) -> list[Verdict | None]:
    """Both demo dates at once ("your twin is on 2 dates right now"). Each lane pauses for its
    own relay without blocking the other; results come back in `specs` order."""
    return list(await asyncio.gather(*(
        run_date(s.date_id, s.a, s.b, llm, emit, ask_human, paper_score=s.paper_score)
        for s in specs
    )))
