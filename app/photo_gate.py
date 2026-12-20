"""The photo gate: after a date both twins liked, each human sees the other's photo and decides.

Faces matter to attraction, but the AI never rates faces (research.md §2: attraction is partly
private taste). So the twins' date decides whether two people *might* click; the humans then look
at each other, with no name, and each says yes or no. Only a mutual yes unlocks the reveal.

Rules, all code, no LLM call:
- A human who doesn't answer in time has not said yes: no answer = no intro.
- The seeded match has no human present; its twin voted yes, so its side answers yes.
- The outcome sentence at the end of the verdict is written here, never by the model, because the
  narration is recorded once and the human's answer can differ from it.
"""

from app.models import Persona, Verdict

GATE_QUESTION = "Here's who your twin met. Want to meet them?"
GATE_CHIPS = ("Yes, I'd like to meet", "Not for me")
GATE_DEADLINE_S = 45.0
YES, NO = 0, 1                      # chip indexes
INTRO_SENTENCE = "Intro unlocked."  # what human_outcome() appends when the intro is eligible


def photo_url(date_id: str) -> str:
    """Names neither the partner nor their id: the date id is the human's own."""
    return f"/api/dates/{date_id}/photo"


def without_intro_line(summary: str) -> str:
    """The pre-gate summary ends with 'Intro unlocked.'; the gate hasn't decided that yet."""
    summary = summary.rstrip()
    return summary[: -len(INTRO_SENTENCE)].rstrip() if summary.endswith(INTRO_SENTENCE) else summary


def gate_payload(date_id: str, a: Persona, verdict: Verdict) -> dict:
    reason = next((v.reason for v in verdict.votes if v.persona_id == a.id), "")
    return {"question": GATE_QUESTION, "chips": list(GATE_CHIPS), "deadline_s": GATE_DEADLINE_S,
            "photo_url": photo_url(date_id), "summary": without_intro_line(verdict.summary),
            "chemistry": verdict.chemistry_score, "paper_score": verdict.paper_score,
            "your_twin_reason": reason}


def human_record(persona: Persona, answer: str, source: str) -> dict:
    """A's side. Only the exact first chip is a yes: free text, empty text and a timeout are a no."""
    said_yes = source == "human" and answer.strip().casefold() == GATE_CHIPS[YES].casefold()
    chip = YES if said_yes else NO
    if source != "human" or not answer.strip():
        source = "timeout"
    answer = GATE_CHIPS[chip]
    return {"side": "a", "persona_id": persona.id, "answer": answer, "chip": chip, "source": source}


def persona_record(persona: Persona) -> dict:
    """B's side: the match has no human here, and its twin already voted yes."""
    return {"side": "b", "persona_id": persona.id, "answer": GATE_CHIPS[YES], "chip": YES,
            "source": "persona"}


def is_met(answers: list[dict]) -> bool:
    return bool(answers) and all(ans["chip"] == YES for ans in answers)


def outcome_sentence(a: Persona, b: Persona, answers: list[dict]) -> str:
    """Why nothing was shared, in plain words (empty when both said yes)."""
    parts = []
    for ans in answers:
        if ans["chip"] == YES:
            continue
        who = a if ans["side"] == "a" else b
        if ans["source"] == "timeout":
            parts.append(f"{who.name} didn't answer the photo check")
        else:
            seen = "their photo" if ans["side"] == "a" else "the photo"
            parts.append(f"{who.name} passed after seeing {seen}")
    return f"{' and '.join(parts)}, so nothing was shared." if parts else ""


def apply_gate(verdict: Verdict, a: Persona, b: Persona, answers: list[dict]) -> Verdict:
    """The final verdict: unchanged on a mutual yes; on a no the intro is withdrawn and the last
    sentence says why (the recorded narration before it stays as it was)."""
    if is_met(answers):
        return verdict
    summary = f"{without_intro_line(verdict.summary)} {outcome_sentence(a, b, answers)}".strip()
    return verdict.model_copy(update={"intro_unlocked": False, "summary": summary})
