"""Date Orchestrator: plain Python, not an LLM. It sits between two isolated twins.

The twins never talk directly. Each turn the orchestrator asks one twin for a JSON reply, runs the
guardrails on its speech, and passes only the cleaned speech to the other twin. Owning control
flow in code keeps every date replayable (deterministic call ids) and testable (fake LLM).

Flow: handshake -> 18 alternating turns in three scenes (A, the demo human's twin, opens):
café 1-6 (mix-up at 3), a walk 7-12 (rain at 7), somewhere quiet 13-18 (a deeper moment at 13)
-> four checkpoints where BOTH humans answer (c1-c3 before turns 3, 7 and 13 steer their twins;
c4 after the goodbye feeds the decision) -> votes + verdict from the evaluator.

Between checkpoints, A's twin may also ask its own human a casual question when the date raises
something its record doesn't cover (at most two per date, see `ask_open`). Each answered
check-in or ask becomes a `learned` event, which the app keeps on the human's companion and twin.

Why both humans: the twins are only a model of their people, and each person's own perception
is the strongest predictor of how a relationship goes (Joel et al. 2020, docs/research.md §2.1).
A's human answers through `ask_human` (pause/resume); B is a seeded match with no human present,
so B's answers come from its persona, instantly.
"""

import asyncio
import contextlib
import importlib
import logging
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable, NamedTuple

from app.guardrails import check_speech
from app.handshake import run_handshake
from app.llm import LLM, LLMError
from app.models import AskHuman as HumanQuestion
from app.models import DateEvent, DirectorEvent, Persona, TurnOutput, Verdict
from app.photo_gate import GATE_DEADLINE_S, apply_gate, gate_payload, human_record, is_met, persona_record
from app.prompts import (
    CHECKPOINTS, DATE_TURNS, DIRECTOR_SCRIPT, EXCHANGE_TAGS, FINAL_CHECKPOINT, RECEIVER_TAGS,
    ASK_EXAMPLE_ABOUT, SCENES, Checkpoint, ask_answer_note, ask_chip_for_answer, ask_invite, ask_memo,
    checkpoint_before, chip_for_answer, chip_for_persona, director_events, earlier, follow_up,
    friction_memo, opening_scene, partner_utterance, relay_guidance, scene, scene_memory,
    scene_of, shorten, stage_hint, turn_note, twin_system_prompt,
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

# When A's twin may ask its human (see `DateRun.ask_open`). Not in the opening (nothing to be
# unsure about yet), not in the goodbye, at most two per date, and never right next to another
# pause: a human answering question after question would feel the machinery behind the chat.
MAX_ASKS = 2
ASK_FIRST_TURN, ASK_LAST_TURN = 3, 16
ASK_SPACING = 2          # an ask needs more than this many turns between it and any other pause
# Cheap code check on top of the prompt: a question that names the partner or the date would
# tell the human what is going on in the background.
_GIVES_AWAY = re.compile(r"\b(twin|tonight|your date|this date|the date|on a date)\b", re.IGNORECASE)


def _evaluator():
    """Imported on use, so tests can swap the evaluator through sys.modules."""
    return importlib.import_module("app.evaluator")


@dataclass
class TwinSeat:
    """One twin's private side of the table.

    Isolation lives here: `messages` holds only this twin's own past JSON replies and what it
    was told (partner speech, scenes, private notes). It never sees the partner's thoughts.

    Memory is compressed per scene to keep 18 turns inside the Groq free tier (8000 tokens a
    minute across two concurrent dates): the current scene stays verbatim, each finished scene
    becomes a few short lines (what the partner said, what this twin privately thought), built
    in code so replays stay exact.
    """
    persona: Persona
    system: str
    messages: list[dict] = field(default_factory=list)   # the current scene, verbatim
    inbox: list[str] = field(default_factory=list)
    memories: list[str] = field(default_factory=list)    # one compressed block per past scene
    notes: list[str] = field(default_factory=list)       # the current scene, for its memory
    unread: list[str] = field(default_factory=list)      # heard partner lines not yet flushed

    def hear(self, text: str) -> None:
        self.inbox.append(text)

    def note(self, text: str) -> None:
        """Something for this scene's memory, kept in order with the lines heard around it."""
        self.unread.append(text)

    def hear_partner(self, speech: str) -> None:
        self.hear(partner_utterance(speech))
        self.unread.append(f"They said: {partner_utterance(shorten(speech))}")

    def next_messages(self, hint: str | None = None) -> list[dict]:
        """Flush everything heard since the last turn into one user message.

        `hint` rides along on this call only and is not kept in history: the stage hint matters
        for the current turn, and keeping all of them would grow every later prompt."""
        self.messages.append({"role": "user", "content": "\n".join(self.inbox)})
        self.inbox.clear()
        self.notes += self.unread
        self.unread.clear()
        sent = list(self.messages)
        if self.memories:
            sent[0] = {"role": "user", "content": f"{earlier(self.memories)}\n{sent[0]['content']}"}
        if hint:
            sent[-1] = {"role": "user", "content": f"{sent[-1]['content']}\n{hint}"}
        return sent

    def remember(self, output: TurnOutput) -> None:
        # Null fields (no ask, no dealbreaker) are left out: they would only add characters to
        # every later prompt of this scene.
        self.messages.append({"role": "assistant",
                              "content": output.model_dump_json(exclude_none=True)})
        self.notes.append(f"You said: \"{shorten(output.speech, 100)}\" (you thought: "
                          f"{shorten(output.internal_thought)})")

    def close_scene(self, title: str) -> None:
        """Fold the finished scene into memory. Partner lines not yet answered stay unread, so
        the line this twin must reply to next is still sent verbatim."""
        if self.notes:
            self.memories.append(scene_memory(title, self.notes))
        self.messages.clear()
        self.notes.clear()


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
        # A's chip at each steering checkpoint and each honoured twin ask, in order, e.g. "201"
        self.branch = ""
        self.turns: list[dict] = []           # [{turn, speaker, speech, private: TurnOutput}]
        self.checkpoints: list[dict] = []     # the `checkpoint` event payloads, in order
        self.asks: list[int] = []             # turns after which A's twin asked its human

    # ------------------------------------------------------------ ids and events

    def call_prefix(self) -> str:
        """`maya-leo` before c1, then `maya-leo/b0`, `maya-leo/b02`, `maya-leo/b021`: each path
        through the checkpoints records separately (one digit per answered checkpoint, and one
        per honoured twin ask, in the order they happen: an ask after turn 9 makes `b021` out of
        `b02` before c3 adds its digit)."""
        pair = f"{self.a.id}-{self.b.id}"
        return f"{pair}/b{self.branch}" if self.branch else pair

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
            for event in director_events(turn):
                await self.direct(event)
            checkpoint = checkpoint_before(turn)
            if checkpoint:
                await self.checkpoint(checkpoint, turn)
            output = await self.take_turn(turn, speaker, listener)
            if output.ask_human:
                await self.twin_ask(turn, output.ask_human)

        if self.max_turns < DATE_TURNS:       # a partial tuning run: no votes, no verdict
            await self.set_status("done", reason=f"Stopped after turn {self.max_turns}")
            return None
        # c4 comes after the goodbye and before the votes, so the twins vote on the date alone.
        await self.checkpoint(FINAL_CHECKPOINT, DATE_TURNS)
        return await self.finish()

    async def direct(self, event: DirectorEvent) -> None:
        """Narrate an event to both twins. A new scene first folds the last one into memory."""
        await self.send("director", event.model_dump())
        if event.kind == "scene_change":
            title = SCENES[scene_of(event.turn - 1)].title
            for seat in self.seats.values():
                seat.close_scene(title)
        memo = friction_memo(event)
        for seat in self.seats.values():
            seat.hear(scene(event))
            if memo:
                seat.note(memo)

    # ------------------------------------------------------------ checkpoints (both humans)

    async def checkpoint(self, cp: Checkpoint, turn: int) -> None:
        """Pause for A's human, answer for B from its persona, steer both, report both."""
        await self.send("pause", {"kind": "checkpoint", "turn": turn, "question": cp.question,
                                  "chips": list(cp.chips), "deadline_s": RELAY_TIMEOUT_S,
                                  "checkpoint": cp.number})
        await self.set_status("awaiting_human")
        a_answer = await self.user_answer(cp)
        await self.send("resume", {"kind": "checkpoint", "turn": turn,
                                   "answer": a_answer["answer"], "source": a_answer["source"],
                                   "chip": a_answer["chip"], "checkpoint": cp.number})
        if cp.steers and a_answer["source"] == "human":    # c4 is a verdict on them, not about you
            await self.learned(cp.question, a_answer["answer"], "checkpoint")
        await self.set_status("running")
        b_answer = self.partner_answer(cp)

        if cp.steers:
            self.branch += str(a_answer["chip"])
            # Only a human's own answer becomes a note. An answer derived from the persona (A's
            # timeout, or B with no human present) would only restate the twin to itself, and
            # can distort it: Zara's words map to "Ask them to fix it, politely" (what her paper
            # self would say), and a note saying so could soften the snap the date must reveal.
            for side, answer in (("a", a_answer), ("b", b_answer)):
                if answer["source"] == "human":
                    persona = self.a if side == "a" else self.b
                    self.seats[persona.id].hear(relay_guidance(persona, cp, answer["answer"]))

        payload = {"checkpoint": cp.number, "turn": turn, "question": cp.question,
                   "answers": [a_answer, b_answer]}
        self.checkpoints.append(payload)
        await self.send("checkpoint", payload)

    async def user_answer(self, cp: Checkpoint) -> dict:
        """A's human, or A's persona when no answer arrives in time."""
        answer, source = await self.ask(cp)
        feel = self.feel(self.a)
        if source == "human" and answer.strip():
            chip = chip_for_answer(cp, answer, self.a, feel)
            if not cp.steers:     # the final yes/maybe/no is a decision: store it as the chip
                answer = cp.chips[chip]
        else:
            chip = chip_for_persona(cp, self.a, feel)
            answer, source = cp.chips[chip], "timeout"
        return self.answer_record("a", self.a, cp, answer, chip, source)

    def partner_answer(self, cp: Checkpoint) -> dict:
        chip = chip_for_persona(cp, self.b, self.feel(self.b))
        return self.answer_record("b", self.b, cp, cp.chips[chip], chip, "persona")

    @staticmethod
    def answer_record(side: str, persona: Persona, cp: Checkpoint, answer: str, chip: int,
                      source: str) -> dict:
        return {"side": side, "persona_id": persona.id, "answer": answer, "chip": chip,
                "source": source, "valence": cp.valences[chip]}

    def feel(self, persona: Persona) -> float:
        """How the date has felt to this person's twin so far (its own signals only)."""
        own = [t["private"] for t in self.turns if t["speaker"] == persona.id]
        return _evaluator().running_chemistry(own)

    async def ask(self, cp: Checkpoint) -> tuple[str, str]:
        return await self.ask_relay(cp.question, list(cp.chips), RELAY_TIMEOUT_S,
                                    f"checkpoint {cp.number}")

    async def ask_relay(self, question: str, chips: list[str], deadline_s: float,
                        what: str) -> tuple[str, str]:
        try:
            return await asyncio.wait_for(
                self.ask_human(self.date_id, question, chips, deadline_s),
                deadline_s + RELAY_SAFETY_MARGIN_S,
            )
        except Exception:   # a broken relay must not end the date; treat it as no answer
            log.warning("%s of %s got no answer", what, self.date_id, exc_info=True)
            return "", "timeout"

    async def learned(self, question: str, answer: str, kind: str) -> None:
        """The human told their companion something: the app keeps it (app/main.py)."""
        await self.send("learned", {"question": question, "answer": answer, "kind": kind})

    # ------------------------------------------------------------ A's twin asks its own human

    def ask_open(self, turn: int) -> bool:
        """Whether an ask after `turn` would be honoured. Pauses are placed by how many turns
        have been spoken when they happen: c1-c3 before turns 3, 7 and 13 (after 2, 6, 12), c4
        after 18, an ask after its own turn. With A on odd turns this leaves turns 9 and 15."""
        if not ASK_FIRST_TURN <= turn <= ASK_LAST_TURN or len(self.asks) >= MAX_ASKS:
            return False
        pauses = [cp.turn - 1 if cp.steers else cp.turn for cp in CHECKPOINTS] + self.asks
        return all(abs(turn - at) > ASK_SPACING for at in pauses)

    def usable_ask(self, ask: HumanQuestion | None, speaker: Persona,
                   turn: int) -> HumanQuestion | None:
        """Only A has a human to ask (B is a seeded match), and only when the rules allow."""
        if ask is None or speaker.id != self.a.id or not self.ask_open(turn):
            return None
        text = ask.question
        if _GIVES_AWAY.search(text) or re.search(rf"\b{re.escape(self.b.name)}\b", text, re.I):
            log.info("dropped a twin ask that gave the date away: %r", text)
            return None
        # The companion texts the human, so a question naming them is about them, not to them
        # ("What would Maya text a friend…"); an ask that copied the prompt's example is no ask.
        if (re.search(rf"\b{re.escape(self.a.name)}\b", text, re.I)
                or ask.about.strip().lower() == ASK_EXAMPLE_ABOUT.replace("NAME", self.a.name).lower()):
            log.info("dropped a twin ask not written to its human: %r", text)
            return None
        return ask

    async def twin_ask(self, turn: int, ask: HumanQuestion) -> None:
        """Pause for A's human like a checkpoint; the answer adds a branch digit and reaches only
        A's twin, as a private note before its next turn."""
        await self.send("pause", {"kind": "twin_ask", "turn": turn, "question": ask.question,
                                  "chips": list(ask.chips), "deadline_s": RELAY_TIMEOUT_S,
                                  "about": ask.about, "checkpoint": None})
        await self.set_status("awaiting_human")
        answer, source = await self.ask_relay(ask.question, list(ask.chips), RELAY_TIMEOUT_S,
                                              f"twin ask after turn {turn}")
        answer = answer.strip()
        if source == "human" and answer:
            chip = ask_chip_for_answer(ask.chips, answer)
            chip = 0 if chip is None else chip      # no overlap: the twin's own best guess
        else:
            answer, source, chip = "", "timeout", 0
        await self.send("resume", {"kind": "twin_ask", "turn": turn, "answer": answer,
                                   "source": source, "chip": chip, "checkpoint": None})
        if source == "human":
            await self.learned(ask.question, answer, "twin_ask")
        await self.set_status("running")

        self.asks.append(turn)
        self.branch += str(chip)
        seat = self.seats[self.a.id]
        seat.hear(ask_answer_note(self.a, ask.question, answer))
        if answer:
            seat.note(ask_memo(self.a, ask.question, answer))

    # ------------------------------------------------------------ turns

    async def take_turn(self, turn: int, speaker: Persona, listener: Persona) -> TurnOutput:
        seat = self.seats[speaker.id]
        beat = follow_up(turn)
        if beat:
            seat.hear(beat)
        seat.hear(turn_note(turn))
        hint = stage_hint(turn)
        if speaker.id == self.a.id and self.ask_open(turn):
            hint = f"{hint}\n{ask_invite(speaker, required=not self.asks)}"
        raw = await self.llm.complete_json(call_id=self.call_id(turn, speaker), system=seat.system,
                                           messages=seat.next_messages(hint), schema=TurnOutput)

        speech, hits = check_speech(speaker, raw)
        # An ask that won't be honoured is dropped here, so the curtain never shows a question
        # nobody was asked.
        output = raw.model_copy(update={"speech": speech or "...",
                                        "signal_tags": self.plausible_tags(raw, listener, turn),
                                        "ask_human": self.usable_ask(raw.ask_human, speaker, turn)})
        seat.remember(output)                       # the twin remembers what was actually said
        self.seats[listener.id].hear_partner(output.speech)

        for hit in hits:
            await self.send("guardrail", hit.model_dump())
        self.turns.append({"turn": turn, "speaker": speaker.id, "speech": output.speech,
                           "private": output})
        chemistry = _evaluator().running_chemistry([t["private"] for t in self.turns])
        await self.send("turn", {"turn": turn, "speaker": speaker.id,
                                 "speaker_name": speaker.name, "speech": output.speech,
                                 "private": output.model_dump(), "chemistry": chemistry})
        return output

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
                                              self.call_prefix(), checkpoints=self.checkpoints)
        for vote in verdict.votes:
            await self.send("vote", vote.model_dump())
        if verdict.intro_unlocked:      # both twins and both humans said yes: now the faces
            verdict = await self.photo_gate(verdict)
        await self.send("verdict", verdict.model_dump())
        await self.set_status("done")
        return verdict

    async def photo_gate(self, verdict: Verdict) -> Verdict:
        """Show each human the other's photo (no name) and ask. Only a mutual yes keeps the intro;
        no answer in time counts as no. No LLM call: the narration stays as recorded."""
        payload = gate_payload(self.date_id, self.a, verdict)
        await self.send("photo_gate", payload)
        await self.set_status("awaiting_human")
        answer, source = await self.ask_relay(payload["question"], payload["chips"],
                                              GATE_DEADLINE_S, "photo gate")
        answers = [human_record(self.a, answer, source), persona_record(self.b)]
        await self.send("photo_answer", {"answers": answers, "met": is_met(answers)})
        await self.set_status("running")
        return apply_gate(verdict, self.a, self.b, answers)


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
    (`max_turns` < 18, for cheap prompt tuning) or something fails (an `error` event says what).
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
    own checkpoints without blocking the other; results come back in `specs` order."""
    return list(await asyncio.gather(*(
        run_date(s.date_id, s.a, s.b, llm, emit, ask_human, paper_score=s.paper_score)
        for s in specs
    )))
