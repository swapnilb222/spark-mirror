"""Shared data contracts. Every module builds on these; change them only on purpose.

Naming: the *paper* profile is what a person says about themselves; the *twin* is how they act.
"""

from typing import Literal, get_args

from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------- people

Gender = Literal["man", "woman", "non-binary"]


class Trait(BaseModel):
    name: str
    evidence: str                      # a verbatim quote that supports the trait
    confidence: float = Field(ge=0, le=1)
    status: Literal["active", "disputed"] = "active"


class Twin(BaseModel):
    traits: list[Trait]
    pacing: str
    humor: str
    conflict_style: str
    stress_response: str
    voice_anchors: list[str]
    private_goals: list[str]
    # Where this person's life is heading (where they'll live, when they want to settle). True,
    # and it matters to them, but no profile field or dealbreaker asks about it, and the twin-fit
    # formula never reads it: only a conversation can bring it out.
    life_plans: str = ""


class Paper(BaseModel):
    headline: str
    self_traits: list[str]
    values: list[str]
    interests: list[str]


class Dealbreaker(BaseModel):
    fact: str                          # key into Persona.facts
    rejects: bool                      # the fact value that rules a match out
    label: str


class Persona(BaseModel):
    id: str
    role: Literal["demo_human", "match", "user"]
    name: str
    age: int
    job: str
    city: str
    gender: Gender
    interested_in: list[Gender]
    facts: dict[str, bool]             # self-reported; the handshake trusts these
    dealbreakers: list[Dealbreaker]
    paper: Paper
    twin: Twin


# ---------------------------------------------------------------- matching

class MatchCandidate(BaseModel):
    persona_id: str
    name: str
    paper_score: float                 # 0..100, from paper profiles only (what people SAY)
    twin_score: float | None = None    # 0..100, behavioral fit between the twins (how people ACT)
    twin_reasons: list[str] = []       # e.g. "+15 Dev needs reassurance; Noor gives it"
    status: Literal["eligible", "blocked_handshake", "filtered_preferences"]
    reason: str | None = None          # e.g. "Dealbreaker: Smoking"
    pick: Literal["paper", "twin"] | None = None   # which of the two dates this candidate gets
    # Public dating-card details, so the match list reads like profiles (never the twin itself).
    age: int | None = None
    job: str | None = None
    city: str | None = None
    headline: str | None = None


class HandshakeExchange(BaseModel):
    asker: str                         # persona id
    question: str                      # the dealbreaker label, never the asker's full profile
    answer: Literal["compatible", "incompatible"]


class HandshakeResult(BaseModel):
    passed: bool
    exchanges: list[HandshakeExchange]
    failed_on: str | None = None       # dealbreaker label


# ---------------------------------------------------------------- the date

# Grounded in docs/research.md §3b (responsiveness, follow-up questions, reciprocal disclosure,
# capitalization, repair). Tags about the partner are emitted by the receiver: responsiveness is
# what the partner feels, and it stops a twin awarding itself virtue tags.
SignalTag = Literal[
    "FELT_UNDERSTOOD", "FOLLOW_UP_QUESTION", "DISCLOSED", "CELEBRATED", "SHARED_LAUGH",
    "REPAIR_ATTEMPT", "VALUES_ALIGN",
    "DISMISSED", "VALUES_CLASH", "BOUNDARY_HIT", "PACING_CLASH", "RUDE_TO_STAFF", "MIRRORING",
]

# Tags from before the research pass, so older recordings and models that use them still score.
# ANXIETY_SPIKE is dropped on purpose (private nervousness is a poor signal; vibe_delta covers it).
LEGACY_TAGS = {
    "CURIOUS_QUESTION": "FOLLOW_UP_QUESTION",
    "REASSURED": "FELT_UNDERSTOOD",
    "PLAN_OFFERED": "REPAIR_ATTEMPT",
}


class TurnOutput(BaseModel):
    """What a twin returns each turn. Only `speech` ever reaches the partner."""
    internal_thought: str
    speech: str
    signal_tags: list[SignalTag] = []
    vibe_delta: float = Field(default=0, ge=-1, le=1)
    dealbreaker_touched: str | None = None   # label of a dealbreaker the turn touched, if any

    # Models sometimes invent a tag or overshoot the range. Losing the whole turn (thought, tags)
    # to the speech-only fallback over one bad tag would hurt scoring more than ignoring the tag.
    @field_validator("signal_tags", mode="before")
    @classmethod
    def _drop_unknown_tags(cls, tags):
        if not isinstance(tags, list):
            return []
        known = set(get_args(SignalTag))
        normalized = [t.strip().upper() for t in tags if isinstance(t, str)]
        normalized = [LEGACY_TAGS.get(t, t) for t in normalized]
        return list(dict.fromkeys(t for t in normalized if t in known))   # keep order, no repeats

    @field_validator("vibe_delta", mode="before")
    @classmethod
    def _clamp_vibe(cls, value):
        try:
            return max(-1.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0


class GuardrailEvent(BaseModel):
    rule: Literal["personal_info", "no_commitments", "dealbreaker"]
    speaker: str
    original: str
    replacement: str


class DirectorEvent(BaseModel):
    turn: int
    # Three scenes: café (mix-up), a walk (rainstorm), somewhere quiet (a deeper moment).
    kind: Literal["cafe_mixup", "rainstorm", "quiet_moment", "scene_change"]
    text: str


class Vote(BaseModel):
    persona_id: str
    yes: bool
    reason: str


class Evidence(BaseModel):
    turn: int
    speaker: str
    quote: str
    why: str


# ANXIETY_SPIRAL: two people whose traits look complementary (both warm, both curious) but who,
# under stress, each wait to be reassured and nobody makes a plan: only an interaction shows it.
# HIDDEN_VALUES: what each wants from life (where to live, when to settle) is in no profile field
# and no dealbreaker, so every pre-date check passes; it only comes out when they open up.
ClashType = Literal["MIRROR_TRAP", "PACING_MISMATCH", "EMERGENT_DEALBREAKER", "CHAMELEON",
                    "ANXIETY_SPIRAL", "HIDDEN_VALUES"]


class Verdict(BaseModel):
    paper_score: float                 # 0..100
    chemistry_score: float             # 0..100, computed from signals, never invented by an LLM
    clash_type: ClashType | None
    summary: str
    evidence: list[Evidence]
    votes: list[Vote]
    intro_unlocked: bool               # only on a mutual yes
    # Transcript metrics computed in code (docs/research.md §3c), e.g. {"lsm": 0.82,
    # "followup_rate": 0.4, "reciprocity": 0.7, "repair": 1.0, "balance": 0.9}. Shown in the curtain.
    metrics: dict[str, float] = {}
    # Each part of the chemistry composite (§3f), 0..100: {"signals", "responsiveness", ...}.
    components: dict[str, float] = {}


class DateEvent(BaseModel):
    """One Server-Sent Event on a date stream. See CLAUDE.md > Contracts for payloads."""
    type: Literal["status", "handshake", "director", "turn", "guardrail", "pause", "resume",
                  "checkpoint", "vote", "photo_gate", "photo_answer", "verdict", "reveal", "error"]
    # reveal: mutual yes only, after the photo gate
    date_id: str
    payload: dict
