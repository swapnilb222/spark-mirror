from app.db import load_personas
from app.handshake import run_handshake
from app.models import Dealbreaker, Persona

CAST = {p["id"]: Persona(**p) for p in load_personas()}


def test_smoker_is_blocked_on_the_first_question():
    result = run_handshake(CAST["maya"], CAST["sam"])
    assert not result.passed
    assert result.failed_on == "Smoking"
    assert len(result.exchanges) == 1
    first = result.exchanges[0]
    assert (first.asker, first.question, first.answer) == ("maya", "Do you smoke?", "incompatible")


def test_compatible_pair_passes_with_every_question_asked():
    result = run_handshake(CAST["maya"], CAST["leo"])
    assert result.passed and result.failed_on is None
    assert [e.answer for e in result.exchanges] == ["compatible", "compatible"]


def test_self_reported_facts_are_trusted():
    # Zara says she is never rude to staff, so only the date itself can reveal it.
    assert run_handshake(CAST["dev"], CAST["zara"]).passed


def test_both_sides_ask_their_own_dealbreakers():
    picky_leo = CAST["leo"].model_copy(update={
        "dealbreakers": [Dealbreaker(fact="drinks_heavily", rejects=True, label="Heavy drinking")]})
    drinking_maya = CAST["maya"].model_copy(update={
        "facts": {**CAST["maya"].facts, "drinks_heavily": True}})
    result = run_handshake(drinking_maya, picky_leo)
    assert not result.passed
    assert result.exchanges[-1].asker == "leo"
    assert result.failed_on == "Heavy drinking"


def test_unreported_fact_counts_as_compatible():
    silent_leo = CAST["leo"].model_copy(update={"facts": {}})
    assert run_handshake(CAST["maya"], silent_leo).passed


def test_unknown_fact_is_asked_by_its_label():
    gambler_check = Dealbreaker(fact="gambles", rejects=True, label="Gambling")
    maya = CAST["maya"].model_copy(update={"dealbreakers": [gambler_check]})
    result = run_handshake(maya, CAST["leo"])
    assert "Gambling" in result.exchanges[0].question


def test_no_profile_details_travel_in_the_exchange():
    result = run_handshake(CAST["dev"], CAST["noor"])
    for exchange in result.exchanges:
        assert exchange.answer in ("compatible", "incompatible")
        assert "Amman" not in exchange.question and "Librarian" not in exchange.question
