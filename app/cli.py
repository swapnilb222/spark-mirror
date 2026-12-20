"""Run a date in the terminal, to build and tune the engine before any UI exists.

    python -m app.cli date maya leo
    python -m app.cli date maya leo --answer 1 --turns 4        # cheap check of the café mix-up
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
from app.models import DateEvent, Persona
from app.orchestrator import run_date
from app.prompts import DATE_TURNS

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
    speaker = bold(f"{p['turn']:>2} {p['speaker_name']}:")
    return f"\n{speaker} {p['speech']}\n{dim(details)}"


def show_director(p: dict) -> str:
    return style(f"\n*** {p['kind']}: {p['text']}", "33")


def show_guardrail(p: dict) -> str:
    return style(f"  !! guardrail {p['rule']} ({p['speaker']}): \"{p['original']}\" -> "
                 f"\"{p['replacement']}\"", "31")


def show_pause(p: dict) -> str:
    chips = "  ".join(f"[{i}] {chip}" for i, chip in enumerate(p["chips"]))
    return style(f"\n|| paused for the human ({p['deadline_s']:.0f}s): {p['question']}\n   {chips}", "36")


def show_resume(p: dict) -> str:
    return style(f">> resumed: \"{p['answer']}\" ({p['source']}, branch b{p['chip']})", "36")


def show_vote(p: dict) -> str:
    return f"{bold('vote')} {p['persona_id']}: {'YES' if p['yes'] else 'no'} - {p['reason']}"


def show_verdict(p: dict) -> str:
    lines = [bold(f"\nVERDICT: paper {p['paper_score']:.0f}% -> chemistry {p['chemistry_score']:.0f}%"
                  f" | clash: {p['clash_type'] or '-'} | intro unlocked: {p['intro_unlocked']}"),
             p["summary"]]
    lines += [dim(f"  t{e['turn']} {e['speaker']}: \"{e['quote']}\" ({e['why']})") for e in p["evidence"]]
    return "\n".join(lines)


def show_error(p: dict) -> str:
    return style(f"ERROR: {p['message']}", "31")


PRINTERS = {
    "status": show_status, "handshake": show_handshake, "turn": show_turn,
    "director": show_director, "guardrail": show_guardrail, "pause": show_pause,
    "resume": show_resume, "vote": show_vote, "verdict": show_verdict, "error": show_error,
}


class Printer:
    """Prints each event as it arrives and remembers whether the date hit an error."""

    def __init__(self):
        self.failed = False

    async def __call__(self, event: DateEvent) -> None:
        self.failed |= event.type == "error"
        line = PRINTERS[event.type](event.payload)
        if line:
            print(line, flush=True)


# ---------------------------------------------------------------- the command

def scripted_answer(choice: str):
    """The relay callback: a fixed chip index, or 'auto' to let the twin fall back to itself."""
    async def ask_human(date_id: str, question: str, chips: list[str], timeout_s: float):
        if choice == "auto":
            return "", "timeout"
        return chips[int(choice)], "human"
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
    await run_date(f"{a.id}-{b.id}", a, b, llm, printer, scripted_answer(args.answer),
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
    date.add_argument("--answer", choices=["0", "1", "2", "auto"], default="auto",
                      help="relay chip the human picks (auto = no answer, twin falls back)")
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
