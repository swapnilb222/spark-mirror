"""Pre-date dealbreaker handshake: pure code, no LLM.

Before two twins meet, each side "asks" about its own dealbreakers and the other side answers
only compatible / incompatible from its self-reported facts. Only the question travels between
them; neither side's profile or fact values are revealed. The first incompatibility ends it.

The handshake trusts what people *say* about themselves. That is on purpose: a dealbreaker that
someone lies about (Zara: "kind to everyone") passes here and can only surface in behavior on
the date, which is exactly what the date is for.
"""

from app.models import Dealbreaker, HandshakeExchange, HandshakeResult, Persona

# How each known fact is asked out loud. Unknown facts fall back to the dealbreaker label.
QUESTIONS: dict[str, str] = {
    "smokes": "Do you smoke?",
    "wants_long_term": "Are you looking for something long-term?",
    "drinks_heavily": "Do you drink heavily?",
    "rude_to_staff": "Are you ever rude to waiters or service staff?",
}


def question_for(dealbreaker: Dealbreaker) -> str:
    return QUESTIONS.get(dealbreaker.fact, f"Is this a problem for us: {dealbreaker.label}?")


def answer(dealbreaker: Dealbreaker, responder: Persona) -> str:
    """The responder's only possible reply. A fact they never reported counts as compatible:
    blocking on an unknown would silently hide most new users, and the date's dealbreaker
    guardrail still watches for it."""
    value = responder.facts.get(dealbreaker.fact)
    return "incompatible" if value is dealbreaker.rejects else "compatible"


def run_handshake(a: Persona, b: Persona) -> HandshakeResult:
    """A asks first, then B. Stops at the first incompatible answer."""
    exchanges: list[HandshakeExchange] = []
    for asker, responder in ((a, b), (b, a)):
        for dealbreaker in asker.dealbreakers:
            reply = answer(dealbreaker, responder)
            exchanges.append(HandshakeExchange(
                asker=asker.id, question=question_for(dealbreaker), answer=reply))
            if reply == "incompatible":
                return HandshakeResult(passed=False, exchanges=exchanges,
                                       failed_on=dealbreaker.label)
    return HandshakeResult(passed=True, exchanges=exchanges)
