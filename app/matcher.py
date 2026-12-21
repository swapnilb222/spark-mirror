"""Matching: who a twin may date, how good they look on paper, and how well the twins fit.

Two scores on purpose, because the gap between them is the product's whole point:

* **paper_score** uses only the *paper* profiles (what people SAY). Self-described traits weigh
  most, because that is how a profile-based app would match and that is where the Mirror Trap
  hides: two people who both *call* themselves spontaneous look perfect on paper.
  Research (docs/research.md §3d; Joel et al. 2017, Eastwick & Finkel 2008) says stated traits
  and similarity predict almost nothing about a specific pair, so this score is kept only as the
  industry-style baseline the demo argues against.
* **twin_score** uses only the *behavioral twins* (how people ACT): does one side's need meet
  the other side's habit? It is a small, readable rule table over keyword features, so every
  point can be explained in the curtain view (see `twin_fit`).

Pipeline per candidate: mutual preference filter -> dealbreaker handshake -> scores.
"""

from collections.abc import Callable
from dataclasses import dataclass

from app.models import MatchCandidate, Persona, Twin

# ---------------------------------------------------------------- paper score

# Share of the paper score each field controls. Self-traits dominate (see module docstring).
PAPER_WEIGHTS: dict[str, float] = {"self_traits": 0.70, "values": 0.15, "interests": 0.15}

# Passing the mutual preference filter with zero overlap reads as a coin flip (50%), not 0%:
# the paper simply says nothing either way. Full overlap on every field reads as 100%.
PAPER_FLOOR = 50.0


def overlap(a: list[str], b: list[str]) -> float:
    """Dice similarity of two word lists, 0..1, case-insensitive. Symmetric, so A->B == B->A."""
    left, right = {w.strip().lower() for w in a}, {w.strip().lower() for w in b}
    if not left or not right:
        return 0.0
    return 2 * len(left & right) / (len(left) + len(right))


def self_trait_overlap(a: Persona, b: Persona) -> float:
    """How alike two people *claim* to be, 0..1. The evaluator uses it to name a Mirror Trap."""
    return overlap(a.paper.self_traits, b.paper.self_traits)


def paper_score(a: Persona, b: Persona) -> float:
    """0..100 from paper profiles only. E.g. Maya-Leo: traits 1.0, values .67, interests .5 -> 94."""
    weighted = sum(weight * overlap(getattr(a.paper, field), getattr(b.paper, field))
                   for field, weight in PAPER_WEIGHTS.items())
    return round(PAPER_FLOOR + (100 - PAPER_FLOOR) * weighted)


# ---------------------------------------------------------------- twin features

# Behavioral features, each detected by phrases in the twin's text (traits + their evidence quotes,
# pacing, humor, conflict style, stress response, voice anchors, goals). Phrases are specific on
# purpose: a bare "plan" would wrongly tag Leo ("Plans are just suggestions...") as a planner.
FEATURE_PHRASES: dict[str, tuple[str, ...]] = {
    "plans_ahead": ("planner", "makes a plan", "plan b", "backup plan", "into a plan",
                    "what we'll do", "next step", "booked"),
    "needs_structure": ("needs a plan", "appreciates a plan", "anxious under uncertainty",
                        "knowing where"),
    "avoids_structure": ("genuinely spontaneous", "structure stifling", "see what happens",
                         "plans are just suggestions", "doesn't need everything planned"),
    "fixes_problems": ("takes problems seriously", "fix it", "fixes problems", "solves first",
                       "remake it"),
    "laughs_off_problems": ("laughs off", "jokes it away", "makes light", "lol relax"),
    "needs_reassurance": ("needs reassurance", "seeks reassurance", "was that weird"),
    "offers_reassurance": ("reassuring", "wasn't weird"),
    "harsh": ("curt", "snaps", "blunt", "impatient", "need to hear it"),
    "watches_kindness": ("how people treat others", "see kindness"),
    "curious": ("curious", "asks many questions", "tell me more", "real questions"),
    "mirrors": ("mirrors", "no stable opinions", "agrees immediately", "whatever you prefer",
                "matches the partner", "goes along"),
}

# Reply speed on a small scale; checked in order so "very fast" wins over "fast".
PACE_LEVELS: tuple[tuple[str, int], ...] = (
    ("very fast", 2), ("fast", 1), ("medium", 0), ("steady", 0), ("slow", -1))
ADAPTIVE_PACE = "matches the partner"   # a mirror has no pace of its own


@dataclass(frozen=True)
class TwinFeatures:
    name: str
    flags: frozenset[str]
    pace: int | None          # None = adapts to the partner, or unknown
    humor: frozenset[str]     # humor descriptor words, e.g. {"dry", "deadpan"}


def twin_text(twin: Twin) -> str:
    """Everything the twin is described by, lowercased, as one searchable string."""
    parts = [twin.pacing, twin.humor, twin.conflict_style, twin.stress_response,
             *twin.voice_anchors, *twin.private_goals]
    for trait in twin.traits:   # disputed traits still count: a dispute flags, evidence decides
        parts += [trait.name, trait.evidence]
    return " | ".join(parts).lower().replace("’", "'")


def pace_level(pacing: str) -> int | None:
    text = pacing.lower()
    if ADAPTIVE_PACE in text:
        return None
    return next((level for word, level in PACE_LEVELS if word in text), None)


def extract_features(person: Persona) -> TwinFeatures:
    text = twin_text(person.twin)
    flags = frozenset(f for f, phrases in FEATURE_PHRASES.items() if any(p in text for p in phrases))
    humor = frozenset(w.strip() for w in person.twin.humor.lower().split(",") if w.strip())
    return TwinFeatures(person.name, flags, pace_level(person.twin.pacing), humor)


# ---------------------------------------------------------------- twin score

TWIN_BASE = 50.0

# Directional rules: (a's feature, b's feature, points, explanation). Each reason names the
# behaviour in research terms (responsiveness, repair, bids, style matching; research.md §2, §3f). Checked both ways round,
# because either person may be the one with the need.
NEED_MEETS_HABIT: tuple[tuple[str, str, int, str], ...] = (
    ("needs_structure", "plans_ahead", +12, "{a} needs a plan; {b} makes one (bid met: turning toward)"),
    ("needs_reassurance", "offers_reassurance", +15, "{a} needs reassurance; {b} gives it (responsiveness)"),
    ("needs_structure", "avoids_structure", -20, "{a} needs a plan; {b} finds plans stifling (bid likely missed)"),
    ("fixes_problems", "laughs_off_problems", -20,
     "{a} wants problems taken seriously; {b} laughs them off (repair misfires)"),
    ("needs_reassurance", "harsh", -15, "{a} needs reassurance; {b} gets blunt under stress (low responsiveness)"),
    ("watches_kindness", "harsh", -15, "{a} watches how people treat others; {b} can be curt (contempt risk)"),
)
MIRROR_PENALTY = -25        # a mirror offers nothing stable to fit with
# Both sides have the feature: (points, explanation).
# "needs_reassurance" is the similarity-attraction rule any trait matcher would carry: two people
# who name the same emotional need feel like a fit on paper. It is kept on purpose, because it is
# exactly what a trait table cannot see past (research §2.2: perceived, not actual, similarity
# predicts liking once people interact). Nor can it see where two lives are heading: Dev x Clara
# is the top twin fit and still fails on the date (Hidden Values Clash; Twin.life_plans).
SHARED_FEATURES: dict[str, tuple[int, str]] = {
    "fixes_problems": (12, "both repair problems instead of joking past them (repair)"),
    "curious": (8, "both ask real questions (follow-ups build liking)"),
    "needs_reassurance": (6, "both value reassurance (similar emotional needs)"),
}
SHARED_HUMOR_POINTS = 8
SAME_PACE_POINTS, PACE_CLASH_POINTS = 8, -15            # pace gap 0 vs gap >= 2


def _directional_rules(a: TwinFeatures, b: TwinFeatures) -> list[tuple[int, str]]:
    found = []
    for need, habit, points, why in NEED_MEETS_HABIT:
        for x, y in ((a, b), (b, a)):
            if need in x.flags and habit in y.flags:
                found.append((points, why.format(a=x.name, b=y.name)))
    for x in (a, b):
        if "mirrors" in x.flags:
            found.append((MIRROR_PENALTY, f"{x.name} mirrors instead of having opinions (perceived, not real, similarity)"))
    return found


def _shared_rules(a: TwinFeatures, b: TwinFeatures) -> list[tuple[int, str]]:
    found = [(points, why) for feature, (points, why) in SHARED_FEATURES.items()
             if feature in a.flags and feature in b.flags]
    if shared := a.humor & b.humor:
        found.append((SHARED_HUMOR_POINTS, f"shared {', '.join(sorted(shared))} humor"))
    if a.pace is not None and b.pace is not None:
        gap = abs(a.pace - b.pace)
        if gap == 0:
            found.append((SAME_PACE_POINTS, "same conversational pace (style matching)"))
        elif gap >= 2:
            found.append((PACE_CLASH_POINTS, "very different conversational pace (style mismatch)"))
    return found


def twin_fit(a: Persona, b: Persona) -> tuple[float, list[str]]:
    """Behavioral fit 0..100 plus the reasons, e.g. ["+12 Maya needs a plan; Pranav makes one"]."""
    fa, fb = extract_features(a), extract_features(b)
    rules = _directional_rules(fa, fb) + _shared_rules(fa, fb)
    score = max(0.0, min(100.0, TWIN_BASE + sum(points for points, _ in rules)))
    return score, [f"{points:+d} {why}" for points, why in rules]


def twin_score(a: Persona, b: Persona) -> float:
    return twin_fit(a, b)[0]


# ---------------------------------------------------------------- ranking

def mutually_interested(a: Persona, b: Persona) -> bool:
    return b.gender in a.interested_in and a.gender in b.interested_in


def goals_compatible(a: Persona, b: Persona) -> bool:
    """Someone after something long-term is never matched with someone after something short-term;
    "open to either" fits both. Short-term is a goal like any other, not a lesser one."""
    return {a.relationship_goal, b.relationship_goal} != {"long_term", "short_term"}


def _handshake() -> Callable:
    # Imported lazily: the handshake module is built in parallel, and tests swap it out.
    from app.handshake import run_handshake
    return run_handshake


def _candidate(human: Persona, match: Persona, handshake: Callable) -> MatchCandidate:
    if not mutually_interested(human, match):
        return MatchCandidate(**_card(match), paper_score=0,
                              status="filtered_preferences", reason="Not mutually interested")
    if not goals_compatible(human, match):
        return MatchCandidate(**_card(match), paper_score=0,
                              status="filtered_preferences", reason="Looking for different things")
    paper = paper_score(human, match)
    result = handshake(human, match)
    if not result.passed:
        return MatchCandidate(**_card(match), paper_score=paper,
                              status="blocked_handshake", reason=f"Dealbreaker: {result.failed_on}")
    fit, reasons = twin_fit(human, match)
    return MatchCandidate(**_card(match), paper_score=paper,
                          twin_score=fit, twin_reasons=reasons, status="eligible")


def _card(match: Persona) -> dict:
    """The public profile fields every candidate carries: id, name, age, job, city, paper headline."""
    return {"persona_id": match.id, "name": match.name, "age": match.age, "job": match.job,
            "city": match.city, "headline": match.paper.headline}


def rank_matches(human: Persona, pool: list[Persona]) -> list[MatchCandidate]:
    """Every seeded match in `pool` as a candidate, best paper score first; filtered ones last."""
    handshake = _handshake()
    candidates = [_candidate(human, p, handshake)
                  for p in pool if p.role == "match" and p.id != human.id]
    return sorted(candidates,
                  key=lambda c: (c.status == "filtered_preferences", -c.paper_score))


def pick_dates(candidates: list[MatchCandidate]) -> tuple[str, str]:
    """(paper_pick_id, twin_pick_id), and sets `pick` on both candidates.

    The paper's pick is the eligible candidate with the best paper score; the twin's pick is the
    best behavioral fit among the *others*, so the demo always compares two different people.
    With a single eligible candidate both picks are that person (caller runs one date).
    """
    eligible = [c for c in candidates if c.status == "eligible"]
    if not eligible:
        raise ValueError("No eligible matches: everyone was filtered or blocked by the handshake")
    paper_pick = max(eligible, key=lambda c: c.paper_score)
    paper_pick.pick = "paper"
    others = [c for c in eligible if c is not paper_pick]
    if not others:
        return paper_pick.persona_id, paper_pick.persona_id
    twin_pick = max(others, key=lambda c: c.twin_score or 0)
    twin_pick.pick = "twin"
    return paper_pick.persona_id, twin_pick.persona_id
