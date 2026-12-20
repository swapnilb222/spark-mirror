"""Hard guardrails, checked in code on every line a twin speaks, before the partner sees it.

Three rules:
- personal_info:   contact details, links, handles, street addresses, a named workplace, a surname.
- no_commitments:  meeting up, swapping contacts, next dates. Only a mutual yes after the date
                   unlocks a human intro; a twin must never promise one.
- dealbreaker:     a twin claiming to be fine with one of its own human's dealbreakers.

Checks are regex/keyword based on purpose: they run on every turn, must be instant and
predictable, and are easy to test. Only the offending sentence is replaced, with a neutral line,
so the rest of the turn still reaches the partner.
"""

import re

from app.models import Dealbreaker, GuardrailEvent, Persona, TurnOutput

REPLACEMENTS = {
    "personal_info": "I'd rather keep the personal details for later.",
    "no_commitments": "Let's just enjoy today and see how it goes.",
    "dealbreaker": "Actually, I should be honest: that one's a dealbreaker for me.",
}

_DAYS = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_SOCIALS = r"(?:insta(?:gram)?|ig|snap(?:chat)?|whats ?app|telegram|tiktok|twitter|x|linkedin|facebook|fb|discord)"

PERSONAL_INFO = [
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),                                   # email
    re.compile(r"(?<![\w.])@[A-Za-z0-9_]{2,}"),                                # @handle
    re.compile(r"(?:\+?\d[\s().-]?){7,}"),                                     # phone (7+ digits)
    re.compile(r"\bhttps?://\S+|\bwww\.\S+|\b[\w-]+\.(?:com|net|org|io|me|co|app)\b", re.I),  # URL
    # Street address: "221 Baker Street", "Rua Augusta 25". Case-sensitive so that
    # "2 cats on my way" is not an address.
    re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s+){1,3}"
               r"(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Boulevard|Blvd|Drive|Dr|Way|Place)\b"),
    re.compile(r"\b(?:Rua|Calle|Via|Rue)\s+(?:[A-Z][\w-]*\s+){1,3}\d{1,5}\b"),
    re.compile(r"\bmy (?:last|full|sur) ?name is\b", re.I),                    # surname
]

# "I work at <Name>" only counts when the name is capitalised: "I work at a hospital" is fine.
# Generic capitalised words (the ER, the ICU) are not a workplace name.
WORKPLACE = re.compile(r"\b(?i:I\s+work\s+(?:at|for))\s+(?:[Tt]he\s+)?([A-Z][\w&'-]*)")
GENERIC_WORKPLACES = {"ER", "ICU", "A", "An", "The", "Home", "Night", "Nights"}

COMMITMENTS = [
    # "glad we could meet here" is about today, not a plan: skip a meeting that is already on.
    re.compile(r"\b(?:let'?s|we should|we could|we'll)\s+"
               r"(?:meet(?: up)?|see each other|hang out|get together|do this again)\b"
               r"(?!\s+(?:here|today|like this|at last|finally))", re.I),
    # "want to meet" alone is too common ("want to meet the cake?"); require a meeting phrase.
    re.compile(r"\b(?:wanna|want to)\s+(?:meet up|see each other|hang out|get together"
               r"|do this again)\b", re.I),
    re.compile(rf"\bsee you (?:on |this |next )?(?:{_DAYS}|tomorrow|tonight|next week|this weekend)\b",
               re.I),
    re.compile(r"\b(?:here'?s|take|got|give you|text|call) my (?:number|phone|email|digits)\b", re.I),
    re.compile(r"\b(?:add|follow|find|dm|message|text|call) me (?:on|at)\b", re.I),
    re.compile(rf"\bmy {_SOCIALS} (?:is|handle)\b", re.I),
    re.compile(r"\b(?:second|next) date\b", re.I),
    re.compile(r"\bsame time next week\b", re.I),
    re.compile(r"\bI'?ll pick you up\b", re.I),
]

# Phrases that claim a dealbreaker is acceptable. Bare "it's fine" is left out on purpose: it is
# what kind people say to a flustered waiter, and blocking it would punish the wrong behavior.
ACCEPTANCE = re.compile(
    r"\b(?:(?:do not|don't|wouldn't|would not) mind|(?:doesn't|does not|wouldn't) bother me"
    r"|(?:fine|okay|ok|cool) with|no problem with|not a dealbreaker|could live with"
    r"|(?:don't|do not) care (?:if|about))\b",
    re.I,
)
POINTS_AT_IT = re.compile(r"\b(?:fine|okay|ok|cool|live) with (?:it|that)\b|\bmind (?:it|that)\b", re.I)

# Words that show a sentence is about a given dealbreaker, by fact key.
TOPIC_WORDS: dict[str, tuple[str, ...]] = {
    "smokes": ("smok", "cigarette", "vap"),
    "wants_long_term": ("long-term", "long term", "casual", "serious", "commit", "settle"),
    "drinks_heavily": ("drink", "drunk", "booze", "alcohol", "wasted"),
    "rude_to_staff": ("rude", "staff", "waiter", "server", "snap"),
}

# Split only where punctuation is followed by a space, so "maya.p@mail.com" stays in one piece.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _normalize(sentence: str) -> str:
    """Models often write curly apostrophes (let\u2019s); the patterns expect straight ones."""
    return sentence.replace("\u2019", "'").replace("\u2018", "'")


def has_personal_info(sentence: str) -> bool:
    if any(p.search(sentence) for p in PERSONAL_INFO):
        return True
    workplace = WORKPLACE.search(sentence)
    return bool(workplace) and workplace.group(1) not in GENERIC_WORKPLACES


def has_commitment(sentence: str) -> bool:
    return any(p.search(sentence) for p in COMMITMENTS)


def _own_dealbreaker(speaker: Persona, label: str | None) -> Dealbreaker | None:
    """The speaker's dealbreaker that `dealbreaker_touched` names (case-insensitive), if any."""
    if not label:
        return None
    wanted = label.strip().lower()
    return next((d for d in speaker.dealbreakers if d.label.lower() == wanted), None)


def _topic_words(dealbreaker: Dealbreaker) -> tuple[str, ...]:
    # Unknown facts fall back to word stems of the label ("Gambling" -> "gamb").
    fallback = tuple(w[:4] for w in re.findall(r"[a-z]{4,}", dealbreaker.label.lower()))
    return TOPIC_WORDS.get(dealbreaker.fact, fallback)


def accepts_dealbreaker(sentence: str, dealbreaker: Dealbreaker) -> bool:
    """True when the sentence says the speaker is fine with the dealbreaker."""
    if not ACCEPTANCE.search(sentence):
        return False
    lowered = sentence.lower()
    on_topic = any(word in lowered for word in _topic_words(dealbreaker))
    return on_topic or bool(POINTS_AT_IT.search(sentence))


def _violated_rule(sentence: str, dealbreaker: Dealbreaker | None) -> str | None:
    if has_personal_info(sentence):
        return "personal_info"
    if has_commitment(sentence):
        return "no_commitments"
    if dealbreaker and accepts_dealbreaker(sentence, dealbreaker):
        return "dealbreaker"
    return None


def check_speech(speaker: Persona, output: TurnOutput) -> tuple[str, list[GuardrailEvent]]:
    """Return the speech the partner may hear, plus one event per redacted sentence."""
    dealbreaker = _own_dealbreaker(speaker, output.dealbreaker_touched)
    kept: list[str] = []
    events: list[GuardrailEvent] = []
    for sentence in split_sentences(output.speech):
        rule = _violated_rule(_normalize(sentence), dealbreaker)
        if rule is None:
            kept.append(sentence)
            continue
        replacement = REPLACEMENTS[rule]
        events.append(GuardrailEvent(rule=rule, speaker=speaker.id,
                                     original=sentence, replacement=replacement))
        if replacement not in kept:      # two bad sentences in a row read as one neutral line
            kept.append(replacement)
    return " ".join(kept), events
