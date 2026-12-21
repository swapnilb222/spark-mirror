"""Run a date in the terminal, to build and tune the engine before any UI exists.

    python -m app.cli date maya leo
    python -m app.cli date maya leo --answer 1 --turns 4        # cheap check of the café mix-up
    python -m app.cli date dev clara --answer 2,0,auto,2        # one answer per checkpoint
    python -m app.cli date maya pranav --answer 0,0,0,0,1       # 5th = photo gate (0 yes, 1 no)
    python -m app.cli date maya leo --answer auto,auto,auto,auto,0,1,auto   # 6th+ = twin asks
    MODE=live python -m app.cli date maya leo --record maya     # live run, saved for replay

Speech is printed plainly; everything the partner never sees (thoughts, tags, chemistry) is
dimmed, so the terminal shows the same two layers as the curtain view.
"""

import argparse
import asyncio
import logging
import os
import sys

from app.db import load_personas
from app.llm import RECORDINGS_DIR, Recorder, get_llm
from app.matcher import paper_score
from app.photo_gate import GATE_CHIPS
from app.models import DateEvent, Persona
from app.orchestrator import run_date
from app.orchestrator import MAX_ASKS
from app.prompts import CHECKPOINTS, DATE_TURNS, ask_chip_for_persona

USE_COLOR = sys.stdout.isatty() and not os.getenv("NO_COLOR")


def style(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def dim(text: str) -> str:
    return style(text, "2")


def bold(text: str) -> str:
    return style(text, "1")


# ---------------------------------------------------------------- one printer per event type

def show_status(p: dict) -> str | None:
    # Running / awaiting are already visible from the turns and the pause; only say why it ended.
    if p["state"] == "done" and p.get("reason"):
        return dim(f"[ended] {p['reason']}")
    return None


def show_handshake(p: dict) -> str:
    lines = [f"  {e['asker']} asks \"{e['question']}\" -> {e['answer']}" for e in p["exchanges"]]
    head = "[handshake] passed" if p["passed"] else f"[handshake] BLOCKED on {p['failed_on']}"
    return "\n".join([bold(head), *lines])


def show_turn(p: dict) -> str:
    private = p["private"]
    tags = ", ".join(private["signal_tags"]) or "-"
    details = (f"    thinks: {private['internal_thought']}\n"
               f"    tags: {tags} | vibe {private['vibe_delta']:+.2f} | chemistry {p['chemistry']:.0f}")
    if private.get("dealbreaker_touched"):
        details += f" | dealbreaker touched: {private['dealbreaker_touched']}"
    if private.get("read_on_partner"):
        details += f"\n    reads them: {private['read_on_partner']}"
    speaker = bold(f"{p['turn']:>2} {p['speaker_name']}:")
    return f"\n{speaker} {p['speech']}\n{dim(details)}"


def show_director(p: dict) -> str:
    if p["kind"] == "scene_change":
        return bold(style(f"\n=== new scene (turn {p['turn']}): {p['text']}", "35"))
    return style(f"\n*** {p['kind']}: {p['text']}", "33")


def show_guardrail(p: dict) -> str:
    return style(f"  !! guardrail {p['rule']} ({p['speaker']}): \"{p['original']}\" -> "
                 f"\"{p['replacement']}\"", "31")


def show_pause(p: dict) -> str:
    chips = "  ".join(f"[{i}] {chip}" for i, chip in enumerate(p["chips"]))
    what = (f"twin asks its human ({p.get('about') or 'no reason given'})"
            if p.get("kind") == "twin_ask" else f"checkpoint {p['checkpoint']}")
    return style(f"\n|| {what}, paused for the human ({p['deadline_s']:.0f}s): "
                 f"{p['question']}\n   {chips}", "36")


def show_resume(p: dict) -> str:
    answer = p["answer"] or "(no answer)"
    return style(f">> resumed: \"{answer}\" ({p['source']}, chip {p['chip']})", "36")


def show_learned(p: dict) -> str:
    return dim(f"   companion learned ({p['kind']}): \"{p['question']}\" -> \"{p['answer']}\"")


def show_checkpoint(p: dict) -> str:
    lines = [f"   {a['side']} {a['persona_id']}: \"{a['answer']}\" ({a['source']}, "
             f"valence {a['valence']:+.1f})" for a in p["answers"]]
    return style("\n".join([f"-- checkpoint {p['checkpoint']} answers:", *lines]), "36")


def show_photo_gate(p: dict) -> str:
    chips = "  ".join(f"[{i}] {chip}" for i, chip in enumerate(p["chips"]))
    return style(f"\n|| photo gate, paused for the human ({p['deadline_s']:.0f}s): {p['question']}\n"
                 f"   {chips}\n   photo: {p['photo_url']}", "36")


def show_photo_answer(p: dict) -> str:
    lines = [f"   {a['side']} {a['persona_id']}: \"{a['answer']}\" ({a['source']})"
             for a in p["answers"]]
    return style("\n".join([f"-- photo gate answers (met: {p['met']}):", *lines]), "36")


def show_vote(p: dict) -> str:
    return f"{bold('vote')} {p['persona_id']}: {'YES' if p['yes'] else 'no'} - {p['reason']}"


def show_verdict(p: dict) -> str:
    lines = [bold(f"\nVERDICT: paper {p['paper_score']:.0f}% -> chemistry {p['chemistry_score']:.0f}%"
                  f" | clash: {p['clash_type'] or '-'} | intro unlocked: {p['intro_unlocked']}"),
             p["summary"]]
    lines += [dim(f"  t{e['turn']} {e['speaker']}: \"{e['quote']}\" ({e['why']})") for e in p["evidence"]]
    parts = " · ".join(f"{k} {v:.0f}" for k, v in p.get("components", {}).items())
    if parts:
        lines.append(dim(f"  components: {parts}"))
    return "\n".join(lines)


def show_error(p: dict) -> str:
    return style(f"ERROR: {p['message']}", "31")


PRINTERS = {
    "status": show_status, "handshake": show_handshake, "turn": show_turn,
    "director": show_director, "guardrail": show_guardrail, "pause": show_pause,
    "resume": show_resume, "checkpoint": show_checkpoint, "learned": show_learned,
    "vote": show_vote,
    "photo_gate": show_photo_gate, "photo_answer": show_photo_answer,
    "verdict": show_verdict, "error": show_error,
}


class Printer:
    """Prints each event as it arrives and remembers whether the date hit an error."""

    def __init__(self):
        self.failed = False

    async def __call__(self, event: DateEvent) -> None:
        self.failed |= event.type == "error"
        printer = PRINTERS.get(event.type)
        line = printer(event.payload) if printer else None
        if line:
            print(line, flush=True)


# ---------------------------------------------------------------- the command

CHOICES = ("0", "1", "2", "auto")
GATE_ANSWERS = len(CHECKPOINTS) + 1     # the four checkpoints, then the photo gate
MAX_ANSWERS = GATE_ANSWERS + MAX_ASKS   # ...then the twin's own questions, in order


def parse_answers(value: str) -> list[str]:
    """'1' (every checkpoint) or '2,0,auto,2' (one per checkpoint, in order)."""
    answers = [v.strip() for v in value.split(",")]
    if not 1 <= len(answers) <= MAX_ANSWERS or any(a not in CHOICES for a in answers):
        raise argparse.ArgumentTypeError(
            f"use one of {'|'.join(CHOICES)}, or up to {MAX_ANSWERS} of them comma-separated")
    return answers


def scripted_answer(choices: list[str], human: Persona | None = None):
    """The human callback. Values 1-4 answer the checkpoints in order (with fewer values the
    last one repeats; 'auto' = no answer, the persona answers). The 5th answers the photo gate
    (0 = yes, 1 or 2 = no; 'auto' means yes there, since a real timeout would mean no). Values
    6+ answer the twin's own questions in order; 'auto' (or none given) answers as `human` most
    likely would, the same answer a recording gives, so replay follows the recorded path."""
    questions = [cp.question for cp in CHECKPOINTS]
    asks = 0

    def pick(choice: str, chips: list[str]) -> str:
        return chips[min(int(choice), len(chips) - 1)]

    async def ask_human(date_id: str, question: str, chips: list[str], timeout_s: float):
        nonlocal asks
        if tuple(chips) == GATE_CHIPS:
            choice = choices[min(GATE_ANSWERS - 1, len(choices) - 1)]
            return (chips[0] if choice == "auto" else pick(choice, chips)), "human"
        if question in questions:
            choice = choices[min(questions.index(question), len(choices) - 1)]
            return ("", "timeout") if choice == "auto" else (pick(choice, chips), "human")
        index, asks = GATE_ANSWERS + asks, asks + 1           # the twin asked its human
        choice = choices[index] if index < len(choices) else "auto"
        if choice != "auto":
            return pick(choice, chips), "human"
        return chips[ask_chip_for_persona(chips, human) if human else 0], "human"
    return ask_human


def find_persona(persona_id: str) -> Persona:
    cast = {p["id"]: p for p in load_personas()}
    if persona_id not in cast:
        sys.exit(f"Unknown persona '{persona_id}'. Known: {', '.join(cast)}")
    return Persona(**cast[persona_id])


async def date_command(args: argparse.Namespace) -> int:
    a, b = find_persona(args.a), find_persona(args.b)
    llm = get_llm()
    if args.record:
        if getattr(llm, "mode", "") != "live":
            sys.exit("--record needs live mode: set MODE=live and GROQ_API_KEY.")
        llm = Recorder(llm)

    score = paper_score(a, b)
    print(bold(f"== {a.name} x {b.name} ({b.city}) | paper {score:.0f}% | "
               f"{getattr(llm, 'mode', '?')} mode =="))
    printer = Printer()
    await run_date(f"{a.id}-{b.id}", a, b, llm, printer, scripted_answer(args.answer, a),
                   paper_score=score, max_turns=args.turns)
    if args.record:
        # Saved even after a partial or failed run: replies already paid for are worth keeping.
        print(dim(f"recorded {len(llm.recording)} calls -> {llm.save(RECORDINGS_DIR / f'{args.record}.json')}"))
    return 1 if printer.failed else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    date = commands.add_parser("date", help="run one date between two personas")
    date.add_argument("a", help="the demo human, e.g. maya")
    date.add_argument("b", help="the match, e.g. leo")
    date.add_argument("--answer", type=parse_answers, default=["auto"], metavar="0|1|2|auto[,...]",
                      help="chip the human picks at each checkpoint, e.g. 2,0,auto,2 "
                           "(auto = no answer: the persona answers); a 5th value answers "
                           "the photo gate (0 yes, 1 no, auto yes); a 6th and 7th answer the "
                           "twin's own questions (auto = the human's likely answer)")
    date.add_argument("--turns", type=int, default=DATE_TURNS, choices=range(1, DATE_TURNS + 1),
                      metavar=f"1..{DATE_TURNS}", help="stop early (no verdict) to tune cheaply")
    date.add_argument("--record", metavar="NAME", help=f"save the run to {RECORDINGS_DIR.name}/NAME.json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.ERROR)   # failures already print as ERROR events
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles default to cp1252
    args = parse_args(argv)
    return asyncio.run(date_command(args))


if __name__ == "__main__":
    sys.exit(main())
