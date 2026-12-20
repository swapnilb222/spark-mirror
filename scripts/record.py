"""Record a demo human's two dates (every relay branch) for replay mode.

    .venv\\Scripts\\python scripts\\record.py maya [--branches 0,1,2] [--model qwen/qwen3.8-27b]

Needs GROQ_API_KEY in .env. Each branch costs ~13 calls; the first one also records turns 1-2.
The Groq free tier allows 100 requests a day per model, so a full human (2 dates x 3 branches,
~80 calls) may need two sittings: just run the same command again later. Calls already recorded
are reused, never repeated.

Only complete branches go into data/recordings/<human>.json, which replay mode loads. A branch
cut short by the quota is kept in data/recordings/<human>.partial (not loaded by replay) so the
next run resumes it instead of paying for those calls again.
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
from app.prompts import RELAY_EVENT, RELAYS, chip_for_persona  # noqa: E402


def read(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8")


def branch_order(human: Persona, requested: list[int]) -> list[int]:
    """The branch the twin falls back to on a timeout comes first: it is the one replay uses
    for any answer that has no recording yet, so it matters most."""
    fallback = chip_for_persona(RELAYS[RELAY_EVENT], human)
    return sorted(requested, key=lambda b: b != fallback)


def is_complete(recording: dict[str, str], pair: str, branch: int) -> bool:
    prefix = f"{pair}/b{branch}/"
    return f"{prefix}verdict" in recording and \
        sum(k.startswith(prefix + "vote/") for k in recording) == 2


async def record_branch(human: Persona, partner: Persona, paper: float, branch: int,
                        final: Path, partial: Path) -> bool:
    pair = f"{human.id}-{partner.id}"
    known = {**read(partial), **read(final)}
    if is_complete(known, pair, branch):
        print(f"  {pair} b{branch}: already recorded")
        return True

    recorder = Recorder(get_llm(), reuse=known)
    chip = RELAYS[RELAY_EVENT].chips[branch]
    errors: list[str] = []

    async def emit(event):
        if event.type == "turn":
            print(f"    t{event.payload['turn']:02d} {event.payload['speaker_name']}: "
                  f"{event.payload['speech'][:90]}")
        elif event.type == "verdict":
            v = event.payload
            print(f"    verdict: paper {v['paper_score']:.0f} -> chemistry {v['chemistry_score']:.0f}"
                  f" | clash {v['clash_type']} | intro {v['intro_unlocked']}")
        elif event.type == "error":
            errors.append(event.payload["message"])

    async def answer(date_id, question, chips, timeout_s):
        return chip, "human"

    print(f"  {pair} b{branch} ({chip!r})")
    await run_date(f"record-{pair}", human, partner, recorder, emit, answer, paper_score=paper)

    if errors or not is_complete(recorder.recording, pair, branch):
        write(partial, {**read(partial), **recorder.recording})
        print(f"  stopped: {errors[0] if errors else 'incomplete'}; progress kept in {partial.name}")
        return False
    write(final, {**read(final), **recorder.recording})
    return True


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("human", choices=["maya", "dev"])
    parser.add_argument("--branches", default="0,1,2")
    parser.add_argument("--model", help="override LLM_MODEL for this run")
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
    final = RECORDINGS_DIR / f"{human.id}.json"
    partial = RECORDINGS_DIR / f"{human.id}.partial"

    partners = [people[pid] for pid in dict.fromkeys(pick_dates(candidates))]
    branches = branch_order(human, [int(b) for b in args.branches.split(",")])
    # Branch-major: both dates' main branch first, so a full demo replays as early as possible.
    for branch in branches:
        for partner in partners:
            partner_id = partner.id
            try:
                ok = await record_branch(human, partner, scores[partner_id], branch, final, partial)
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
