"""What a human may see about the other people in the pool: nothing that identifies them, until
both twins say yes.

Spark Mirror's promise is that humans never meet, or even learn who they dated, unless the date
ended in a mutual yes. So every response that goes to a browser passes through here first:

- Candidates and dates are shown under an alias ("Match A") with an opaque id (`m-3f9a1c2e`).
  No name, job, exact age, picture or persona id ever leaves the server before the reveal.
- The handshake says *that* someone failed one of your dealbreakers, never *which* one: telling
  you "blocked: smoking" would tell you a fact about a stranger.
- Twins may say their first name on the date. Before it reaches a browser, the partner's name is
  replaced by the alias everywhere: speech, private thoughts, votes, the summary, evidence.
- On a mutual yes, one `reveal` event unmasks that one person. A failed date never reveals anyone.

This is enforced on the server, not hidden by the page: the browser never receives the data.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass

from app.models import MatchCandidate, Persona

# Opaque ids must not be guessable or linkable across server runs.
_SALT = secrets.token_hex(8)
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


JOB, CITY = "[their job]", "[their city]"      # static/app.js restores these after a reveal


def opaque_id(human_id: str, match_id: str) -> str:
    """Stable for one human-match pair while the server runs; reveals nothing about either."""
    return "m-" + hashlib.sha256(f"{_SALT}|{human_id}|{match_id}".encode()).hexdigest()[:8]


def age_band(age: int | None) -> str | None:
    return f"{age // 10 * 10}s" if age else None


@dataclass(frozen=True)
class Mask:
    """How one match appears to one human before a reveal."""
    real_id: str
    real_name: str
    alias: str
    anon_id: str
    # Other identifying strings and what stands in for them, e.g. ("Melbourne", "[their city]"):
    # never shown before a reveal; the placeholders let the page restore them after one.
    hidden: tuple[tuple[str, str], ...] = ()

    def text(self, value: str) -> str:
        """Replace the partner's name (any case, whole word, possessive too) with the alias, and
        blank out their job and city wherever a twin mentions them."""
        value = re.sub(rf"\b{re.escape(self.real_name)}\b", self.alias, value, flags=re.IGNORECASE)
        for secret, placeholder in self.hidden:
            # "as an operations lead" -> "as [their job]": the article goes with the secret.
            value = re.sub(rf"\b(?:an?\s+)?{re.escape(secret)}\b", placeholder, value,
                           flags=re.IGNORECASE)
        return value

    def apply(self, value):
        """Walk a JSON-like payload; ids become the opaque id, names become the alias."""
        if isinstance(value, dict):
            return {k: self.apply(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.apply(v) for v in value]
        if isinstance(value, str):
            return self.anon_id if value == self.real_id else self.text(value)
        return value


def masks_for(human: Persona, candidates: list[MatchCandidate]) -> dict[str, Mask]:
    """Aliases in the order the human sees the list: people they could date first (A, B, ...)."""
    ordered = sorted(candidates, key=lambda c: c.status == "filtered_preferences")
    return {c.persona_id: Mask(c.persona_id, c.name, f"Match {LETTERS[i % 26]}",
                               opaque_id(human.id, c.persona_id),
                               tuple((x, ph) for x, ph in ((c.job, JOB), (c.city, CITY)) if x))
            for i, c in enumerate(ordered)}


def public_candidate(c: MatchCandidate, mask: Mask) -> dict:
    """A candidate as the human sees it: alias, age band, their own paper headline, the scores."""
    reason = c.reason
    if c.status == "blocked_handshake":
        reason = "Didn't pass your dealbreaker check"     # never which one: that's their private fact
    elif c.status == "filtered_preferences":
        reason = "Not mutually interested"
    return {
        "persona_id": mask.anon_id, "name": mask.alias, "age": None, "age_band": age_band(c.age),
        "job": None, "city": None, "headline": c.headline if c.status != "filtered_preferences" else None,
        "paper_score": c.paper_score, "twin_score": c.twin_score,
        "twin_reasons": [mask.text(r) for r in c.twin_reasons],
        "status": c.status, "reason": reason, "pick": c.pick, "masked": True,
    }


def reveal_payload(match: Persona, mask: Mask) -> dict:
    """Sent once, only after a mutual yes: who the human can now meet."""
    return {"persona_id": mask.anon_id, "id": match.id, "name": match.name, "age": match.age,
            "job": match.job, "city": match.city, "headline": match.paper.headline}
