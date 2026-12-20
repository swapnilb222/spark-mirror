"""Transcript metrics computed in plain code (no LLM), from docs/research.md §3c.

Every metric is noisy on an 18-turn date (~250-600 words a side), so each is computed on the whole
date and used as a modest score component or as corroboration in the curtain view, never alone.
turns = [{turn, speaker, speech, private: TurnOutput or dict}], in order.
"""

import re

from app.models import TurnOutput

WORD = re.compile(r"[a-z]+")

# ---------------------------------------------------------------- tokens


def tokens(text: str) -> list[str]:
    """Lowercase words; contractions split on the apostrophe, "n't" kept as a negation token."""
    text = text.lower().replace("’", "'").replace("n't", " n't ")
    return [w for w in re.findall(r"n't|[a-z]+", text)]


def private(turn: dict) -> TurnOutput:
    out = turn.get("private")
    if out is None:
        return TurnOutput(internal_thought="", speech=turn.get("speech", ""))
    return out if isinstance(out, TurnOutput) else TurnOutput.model_validate(out)


def speakers(turns: list[dict]) -> list[str]:
    return list(dict.fromkeys(t["speaker"] for t in turns))


# ---------------------------------------------------------------- M1 language style matching

# Small open approximations of the 9 LIWC function-word categories (§3c M1; ours, not LIWC's).
LSM_CATEGORIES: dict[str, frozenset[str]] = {name: frozenset(words.split()) for name, words in {
    "personal_pronouns": "i me my mine myself we us our ours you your yours he him his she her "
                         "hers they them their",
    "impersonal_pronouns": "it its this that these those something anything everything nothing "
                           "someone anyone everyone thing",
    "articles": "a an the",
    "conjunctions": "and but or so because although though while if yet whereas",
    "prepositions": "to of in for on with at by from about into over after before under through "
                    "between around",
    "auxiliary_verbs": "am is are was were be been being have has had do does did will would can "
                       "could should shall may might must",
    "adverbs": "very really just so too also then now here there always never even still quite "
               "pretty actually",
    "negations": "no not never none nobody nothing nowhere neither nor cannot n't",
    "quantifiers": "all some many much more most few lots every each any several both enough",
}.items()}


def lsm(words_a: list[str], words_b: list[str]) -> float:
    """Language style matching, 0..1 (§3c M1; Gonzales et al. 2010, Ireland et al. 2011).

    LSM_c = 1 - |p_A - p_B| / (p_A + p_B + 0.0001), averaged over the 9 categories.
    """
    if not words_a or not words_b:
        return 0.0
    scores = []
    for words in LSM_CATEGORIES.values():
        p_a = 100 * sum(w in words for w in words_a) / len(words_a)
        p_b = 100 * sum(w in words for w in words_b) / len(words_b)
        scores.append(1 - abs(p_a - p_b) / (p_a + p_b + 0.0001))
    return sum(scores) / len(scores)


# ---------------------------------------------------------------- M2 follow-up questions

STOPWORDS = frozenset("""about after again also always been before being could didn does doing
from have here just like more most much only other really said should some still such than that
their them then there these they thing think this those very want were what when where which while
will with would your yours yeah okay sure maybe""".split())
FOLLOW_UP_CUES = re.compile(
    r"^(wait|so|and|oh|really)\b|what (was|is) that like|how did (that|you)|what happened|how come"
    r"|why did|tell me more|what made you|do you still")


def stem(word: str) -> str:
    """Crude suffix stripping so 'baking' and 'baked' meet."""
    for suffix in ("ing", "ed", "es", "s", "ly"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def content_words(text: str) -> set[str]:
    return {stem(w) for w in WORD.findall(text.lower()) if len(w) >= 4 and w not in STOPWORDS}


def is_follow_up(speech: str, previous: str) -> bool:
    """A question that builds on the partner's last turn (§3c M2; Huang et al. 2017)."""
    if "?" not in speech:
        return False
    if content_words(speech) & content_words(previous):
        return True
    questions = [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", speech) if "?" in s]
    return any(FOLLOW_UP_CUES.search(q) for q in questions)


# ---------------------------------------------------------------- M3 disclosure

AFFECT = re.compile(r"\b(feel|felt|feeling|love|loved|scared|afraid|nervous|anxious|happy|sad|"
                    r"proud|miss|missed|hate|worried|worry|excited|lonely|hurt|embarrass\w*|"
                    r"honestly|glad|upset)\b")
NARRATIVE = re.compile(r"\b(when i|i remember|i used to|once i)\b")
FIRST_PERSON = frozenset({"i", "me", "my", "mine", "myself"})


def disclosure_depth(turn: dict) -> int:
    """Lexical disclosure proxy 0..4 (§3c M3; heuristic, unvalidated)."""
    text = turn.get("speech", "").lower()
    return (int(sum(w in FIRST_PERSON for w in tokens(text)) >= 2) + int(bool(AFFECT.search(text)))
            + int(bool(NARRATIVE.search(text))) + int("DISCLOSED" in private(turn).signal_tags))


def reciprocity(depths: list[int]) -> tuple[float, float]:
    """(RECIP, ESCALATION) from per-turn depths in order (§3c M3; Sprecher 2013, Aron 1997).

    RECIP = mean over adjacent pairs where the first share was deep (d >= 2) of
    1 - |d_t - d_t+1| / (d_t + d_t+1); 0 if nobody shared deeply. ESCALATION = mean(d, turns 9-16:
    going deeper, the quiet moment, reflecting) minus mean(d, turns 1-2).
    """
    pairs = [(x, y) for x, y in zip(depths, depths[1:]) if x >= 2]
    recip = sum(1 - abs(x - y) / (x + y + 0.0001) for x, y in pairs) / len(pairs) if pairs else 0.0
    late, early = depths[8:16], depths[:2]
    escalation = (sum(late) / len(late) - sum(early) / len(early)) if late and early else 0.0
    return recip, escalation


# ---------------------------------------------------------------- M4 / M5

# The research list (§3c M5) plus close variants: the first recorded dates used "sounds perfect",
# "I like that", "fair enough" for the same move and matched nothing on the narrow list.
APPRECIATION = re.compile(
    r"that'?s (so |really )?(awesome|amazing|great|cool|lovely|wonderful|brilliant|sweet|fair)"
    r"|good for you|i (love|like) (that|this|how)|(sounds|that sounds) (great|perfect|lovely|nice|fun|good)"
    r"|that must (be|have been)|sorry (to hear|that happened|about)"
    r"|that sounds (hard|tough|rough|stressful)|makes (total )?sense|fair enough|i get (that|it)"
    r"|thank(s| you) for (sharing|telling|saying)")


def balance(words_a: int, words_b: int) -> float:
    """Turn-length balance 0..1 (§3c M4). Flag only below 0.4; never reward perfect balance."""
    total = words_a + words_b
    return 1 - abs(words_a - words_b) / total if total else 1.0


def appreciation_count(speech: str) -> int:
    """Appreciation/sympathy phrases in one turn (§3c M5; McFarland et al. 2013 [secondary])."""
    return len(APPRECIATION.findall(speech.lower().replace("’", "'")))


# ---------------------------------------------------------------- M6 repair

# The three friction moments of the 18-turn date, and what counts as meeting each one. The
# mix-up and the rain call for a repair (Gottman et al. 1998 [secondary]); the quiet moment is an
# opening to be personal, met by responsiveness as much as by repair (Reis & Shaver 1988).
FRICTION_TURNS = (3, 7, 13)
REPAIR_TAGS: dict[int, frozenset[str]] = {
    3: frozenset({"REPAIR_ATTEMPT"}),
    7: frozenset({"REPAIR_ATTEMPT"}),
    13: frozenset({"REPAIR_ATTEMPT", "FELT_UNDERSTOOD"}),
}
BREAKS_REPAIR = {"DISMISSED", "RUDE_TO_STAFF"}


def repair_score(turns: list[dict], friction: int) -> float | None:
    """0, 0.5 or 1 for one friction event (§3c M6; Gottman et al. 1998 [secondary]).

    1 = turns f+1..f+2 hold a repair (or, after the quiet moment, feeling understood), no
    DISMISSED/RUDE_TO_STAFF, and the responder (the last of those turns) did not cool down.
    0.5 = tried but only partly landed. None = the date never got that far.
    """
    after = [t for t in turns if friction < t["turn"] <= friction + 2]
    if not after:
        return None
    outs = [private(t) for t in after]
    wanted = REPAIR_TAGS.get(friction, frozenset({"REPAIR_ATTEMPT"}))
    tried = any(wanted & set(o.signal_tags) for o in outs)
    broken = any(BREAKS_REPAIR & set(o.signal_tags) for o in outs)
    landed = outs[-1].vibe_delta >= 0
    if not tried:
        return 0.0
    return 1.0 if landed and not broken else 0.5 if (landed or not broken) else 0.0


# ---------------------------------------------------------------- M7 bids under stress

# The two stressful moments (mix-up, rain). A quiet moment needs no plan.
STRESS_TURNS = (3, 7)
# A concrete proposal for what "we" do next: the bid Driver & Gottman (2004) ask about (§3c M7).
# Our lexical heuristic: "let's wait" is not a plan, "let's duck into the bookshop" is.
PLAN_PROPOSAL = re.compile(
    r"\blet'?s (go|grab|head|find|try|get|duck|run|make|walk|split|share|ask|swap|order|move)"
    r"|\bwe could\b|\bhow about we\b|\bwhy don'?t we\b|\bhere'?s (the plan|what we)"
    r"|\bplan b\b|\bi'?ll (ask|get|tell|grab|order|call|flag|sort|handle)"
    r"|\bthere'?s an? [\w' -]{0,30}(nearby|next door|around the corner|across the (street|road)"
    r"|down the (street|road)|two doors)")
# Seeking reassurance instead of offering a way forward: apologies, "is this okay?", handing the
# decision back. The Anxiety Spiral (two people who both wait to be reassured) is built on this.
REASSURANCE_SEEKING = re.compile(
    r"\bsorry\b|\b(is|was) (this|that|it) (okay|ok|alright|weird|too much)"
    r"|\bare you (okay|ok|sure|alright|having)|\bi hope (that'?s|this is|it'?s) (okay|ok|fine)"
    r"|\bwhat(ever)? (do|would) you (want|prefer|think we should)|\bif you'?d rather"
    r"|\bi don'?t mind\b|\bdo you mind\b|\bwhatever you (think|want|prefer)")


def proposes_plan(speech: str) -> bool:
    return bool(PLAN_PROPOSAL.search(speech.lower().replace("’", "'")))


def seeks_reassurance(speech: str) -> bool:
    return bool(REASSURANCE_SEEKING.search(speech.lower().replace("’", "'")))


def plan_rate(turns: list[dict]) -> float:
    """Share of the stress moments reached where someone proposed a plan in turns f..f+2."""
    reached = [f for f in STRESS_TURNS if any(t["turn"] == f for t in turns)]
    planned = [f for f in reached
               if any(f <= t["turn"] <= f + 2 and proposes_plan(t.get("speech", "")) for t in turns)]
    return len(planned) / len(reached) if reached else 0.0


def stress_vibe(turns: list[dict]) -> float:
    """Sum of vibe_delta over the replies to the stress moments (turns f+1..f+2): did the date
    get warmer or colder each time something went wrong?"""
    return float(sum(private(t).vibe_delta for t in turns
                     if any(f < t["turn"] <= f + 2 for f in STRESS_TURNS)))


# ---------------------------------------------------------------- entry point


def transcript_metrics(turns: list[dict]) -> dict[str, float]:
    """All §3c metrics for one date. Never raises on empty or short input."""
    turns = sorted(turns, key=lambda t: t["turn"])
    sides = speakers(turns)[:2]
    words = {s: [w for t in turns if t["speaker"] == s for w in tokens(t.get("speech", ""))]
             for s in sides}
    m: dict[str, float] = {}
    m["lsm"] = lsm(*(words[s] for s in sides)) if len(sides) == 2 else 0.0

    followups, interrogating = [], 0
    for s in sides:
        own = [(i, t) for i, t in enumerate(turns) if t["speaker"] == s]
        asked = sum(is_follow_up(t.get("speech", ""), turns[i - 1].get("speech", ""))
                    for i, t in own if i > 0)
        questions = sum("?" in t.get("speech", "") for _, t in own)
        disclosures = sum(disclosure_depth(t) >= 2 for _, t in own)
        followups.append(asked / len(own))
        interrogating += int(questions / len(own) >= 0.8 and disclosures <= 1)
    m["followup_rate"] = sum(followups) / len(followups) if followups else 0.0
    # §3f responsiveness input: each side's follow-up rate counts in full from 0.5 up.
    m["followup_capped"] = (sum(min(r / 0.5, 1.0) for r in followups) / len(followups)
                            if followups else 0.0)
    m["interrogating_sides"] = float(interrogating)

    m["reciprocity"], m["escalation"] = reciprocity([disclosure_depth(t) for t in turns])
    m["balance"] = balance(*(len(words[s]) for s in sides)) if len(sides) == 2 else 1.0
    m["appreciation"] = float(sum(appreciation_count(t.get("speech", "")) for t in turns))
    repairs = [r for f in FRICTION_TURNS if (r := repair_score(turns, f)) is not None]
    m["repair"] = sum(repairs) / len(repairs) if repairs else 0.0

    # M7 and the Anxiety Spiral inputs: corroboration in the curtain, a clash rule in the evaluator.
    seeking = [sum(seeks_reassurance(t.get("speech", "")) for t in turns if t["speaker"] == s)
               for s in sides]
    m["reassurance_min"] = float(min(seeking)) if len(seeking) == 2 else 0.0
    m["plan_rate"] = plan_rate(turns)
    m["stress_vibe"] = stress_vibe(turns)
    return {k: round(v, 3) for k, v in m.items()}
