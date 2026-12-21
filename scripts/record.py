"""Record a demo human's two dates for replay mode: one path through the four checkpoints.

    .venv\\Scripts\\python scripts\\record.py maya [--path 000] [--model qwen/qwen3.8-27b]
    .venv\\Scripts\\python scripts\\record.py maya --only leo --name maya-leo --model openai/gpt-oss-120b

Needs GROQ_API_KEY in .env. One date is 18 turns + 2 votes + 1 summary = ~21 calls, so one human
(2 dates) is ~42 and both humans ~84: close to the free tier's 100 requests a day per model. A run
cut short by the quota resumes where it stopped: run the same command again later. Calls already
recorded are reused, never repeated.

The path: at c1-c3 the demo human answers with the chip their own persona points at (the same
chip a timeout would pick, so it is the path replay falls back to); c4 ("would you want to meet
them?") is answered from how their twin felt the date went. `--path 021` records another path
(one digit per steering checkpoint); replay follows the recorded path closest to the judge's.
When the human's twin asks them something mid-date, the recording answers as that human most
likely would (the chip their own twin's words point at, else the twin's own first guess), and
the answer adds its digit to the branch like a checkpoint does.

`--only <partner>` records one date; `--name <file>` writes data/recordings/<file>.json (and
<file>.partial) instead of <human>.json, so two dates can record at once on different models.

Only complete paths go into data/recordings/<human>.json, which replay mode loads. A path cut
short is kept in data/recordings/<human>.partial (not loaded by replay) so the next run resumes it.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import load_personas                            # noqa: E402
from app.llm import RECORDINGS_DIR, LLMError, Recorder, get_llm  # noqa: E402
from app.matcher import pick_dates, rank_matches            # noqa: E402
from app.models import Persona                              # noqa: E402
from app.orchestrator import run_date                       # noqa: E402
from app.photo_gate import GATE_CHIPS                       # noqa: E402
from app.prompts import (CHECKPOINTS, FINAL_CHECKPOINT,      # noqa: E402
                         ask_chip_for_persona, chip_for_persona)

STEERING = [cp for cp in CHECKPOINTS if cp.steers]


def read(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8")


def persona_path(human: Persona) -> str:
    """The human's own chip at c1-c3, e.g. '000' for Maya, '220' for Dev."""
    return "".join(str(chip_for_persona(cp, human)) for cp in STEERING)


def finished_segment(recording: dict[str, str], pair: str) -> str | None:
    """The branch segment of a finished date in `recording` (its verdict and both votes), or
    None. A run records exactly one path, so there is at most one. The segment can't be known
    before the run: twin asks add digits wherever the twin chose to ask."""
    for key in recording:
        if key.startswith(f"{pair}/b") and key.endswith("/verdict"):
            prefix = key[: -len("verdict")]
            if sum(k.startswith(prefix + "vote/") for k in recording) == 2:
                return prefix[len(pair) + 2:-1]
    return None


def path_answers(human: Persona, path: str):
    """ask_human for the recording: chip `path[i]` at the i-th steering checkpoint; at c4 and the
    photo gate no answer, so the orchestrator answers from how the human's twin felt the date
    went; a twin's own question gets the answer this human would most likely give."""
    by_question = {cp.question: int(digit) for cp, digit in zip(STEERING, path)}

    async def answer(date_id, question, chips, timeout_s):
        if question in by_question:
            return chips[by_question[question]], "human"
        if question == FINAL_CHECKPOINT.question or tuple(chips) == GATE_CHIPS:
            return "", "timeout"
        return chips[ask_chip_for_persona(chips, human)], "human"     # the twin asked its human
    return answer


async def record_path(human: Persona, partner: Persona, paper: float, path: str,
                      final: Path, partial: Path) -> bool:
    pair = f"{human.id}-{partner.id}"
    known = {**read(partial), **read(final)}
    # No early "already recorded" check: where the twin asks is only known by running. A rerun
    # of a finished path answers every call from `known` and costs no quota.
    recorder = Recorder(get_llm(), reuse=known)
    errors: list[str] = []

    async def emit(event):
        p = event.payload
        if event.type == "turn":
            print(f"    t{p['turn']:02d} {p['speaker_name']}: {p['speech'][:90]}")
        elif event.type == "pause" and p.get("kind") == "twin_ask":
            print(f"    twin asks ({p['about']}): {p['question']} {p['chips']}")
        elif event.type == "resume" and p.get("kind") == "twin_ask":
            print(f"    answered: {p['answer']!r} (chip {p['chip']})")
        elif event.type == "checkpoint":
            print("    c{}: {}".format(p["checkpoint"], " | ".join(
                f"{a['persona_id']} {a['answer']!r} ({a['source']})" for a in p["answers"])))
        elif event.type == "verdict":
            print(f"    verdict: paper {p['paper_score']:.0f} -> chemistry {p['chemistry_score']:.0f}"
                  f" | clash {p['clash_type']} | intro {p['intro_unlocked']}")
        elif event.type == "error":
            errors.append(p["message"])

    print(f"  {pair} b{path} (+ a digit per twin ask)")
    await run_date(f"record-{pair}", human, partner, recorder, emit, path_answers(human, path),
                   paper_score=paper)

    segment = finished_segment(recorder.recording, pair)
    if errors or segment is None:
        write(partial, {**read(partial), **recorder.recording})
        print(f"  stopped: {errors[0] if errors else 'incomplete'}; progress kept in {partial.name}")
        return False
    fresh = sum(k not in known for k in recorder.recording)
    write(final, {**read(final), **recorder.recording})
    print(f"  {pair} b{segment}: complete ({fresh} new calls)")
    return True


def valid_name(value: str) -> str:
    """A bare file name: recordings must land in data/recordings, nowhere else."""
    if not value or not all(c.isalnum() or c in "-_" for c in value):
        raise argparse.ArgumentTypeError("letters, digits, - and _ only, e.g. maya-leo")
    return value


def valid_path(value: str) -> str:
    if len(value) != len(STEERING) or any(c not in "012" for c in value):
        raise argparse.ArgumentTypeError(f"{len(STEERING)} digits 0-2, one per checkpoint, e.g. 021")
    return value


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("human", choices=["maya", "dev"])
    parser.add_argument("--path", type=valid_path,
                        help="chips at c1-c3 (default: the human's own persona chips)")
    parser.add_argument("--model", help="override LLM_MODEL for this run")
    parser.add_argument("--only", metavar="PARTNER",
                        help="record only the date with this match (default: both picks)")
    parser.add_argument("--name", metavar="FILE", type=valid_name,
                        help="write data/recordings/FILE.json (.partial) instead of <human>.json")
    args = parser.parse_args()

    os.environ["MODE"] = "live"
    if args.model:
        os.environ["LLM_MODEL"] = args.model
    if get_llm().mode != "live":
        print("Live mode needs GROQ_API_KEY in .env.")
        return 1

    people = {p["id"]: Persona(**p) for p in load_personas()}
    human = people[args.human]
    candidates = rank_matches(human, list(people.values()))
    scores = {c.persona_id: c.paper_score for c in candidates}
    name = args.name or human.id
    final = RECORDINGS_DIR / f"{name}.json"
    partial = RECORDINGS_DIR / f"{name}.partial"
    path = args.path or persona_path(human)

    partners = list(dict.fromkeys(pick_dates(candidates)))
    if args.only:
        eligible = [c.persona_id for c in candidates if c.status == "eligible"]
        if args.only not in eligible:
            print(f"--only {args.only}: not an eligible match for {human.name} "
                  f"(eligible: {', '.join(eligible)})")
            return 1
        partners = [args.only]

    for partner_id in partners:
        try:
            ok = await record_path(human, people[partner_id], scores[partner_id], path,
                                   final, partial)
        except LLMError as exc:
            print(f"  stopped: {exc}")
            ok = False
        if not ok:
            print("Run the same command again later to continue.")
            return 2
    print(f"Done: {final}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
