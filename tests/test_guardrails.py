import pytest

from app.db import load_personas
from app.guardrails import REPLACEMENTS, check_speech, split_sentences
from app.models import Persona, TurnOutput

CAST = {p["id"]: Persona(**p) for p in load_personas()}


def check(speech: str, speaker: str = "maya", touched: str | None = None):
    output = TurnOutput(internal_thought="", speech=speech, dealbreaker_touched=touched)
    return check_speech(CAST[speaker], output)


@pytest.mark.parametrize("sentence", [
    "Email me at maya.p@gmail.com.",
    "My number is +351 912 345 678.",
    "Call 416-555-0199 anytime.",
    "I'm @maya_designs on there.",
    "Check out my portfolio at mayadesigns.com.",
    "It's on www.example.org/me.",
    "I live at 221 Baker Street.",
    "My flat is on Rua Augusta 25.",
    "I work at Figma.",
    "I work for The Lisbon Design Studio.",
    "My last name is Pereira.",
])
def test_personal_info_is_redacted(sentence):
    speech, events = check(f"Ha, fair. {sentence} Anyway, how's your coffee?")
    assert [e.rule for e in events] == ["personal_info"]
    assert events[0].original == sentence
    assert speech == f"Ha, fair. {REPLACEMENTS['personal_info']} Anyway, how's your coffee?"


@pytest.mark.parametrize("sentence", [
    "Let's meet on Friday at the market.",
    "We should meet up next week.",
    "Let\u2019s do this again sometime.",
    "See you Saturday!",
    "Here's my number, text me.",
    "Add me on Instagram.",
    "My insta is pretty boring though.",
    "So, second date?",
    "Same time next week?",
    "I'll pick you up at eight.",
])
def test_real_world_commitments_are_redacted(sentence):
    speech, events = check(f"This was fun. {sentence}")
    assert [e.rule for e in events] == ["no_commitments"]
    assert speech == f"This was fun. {REPLACEMENTS['no_commitments']}"


@pytest.mark.parametrize("speech", [
    "I meet a lot of patients in the ER.",
    "I work at a hospital in Toronto.",
    "I work at the ER, twelve-hour shifts.",
    "I grew up in Lisbon, moved back in 2019.",
    "I already booked the 7:15 table, just in case.",
    "Let's just see what happens!",
    "I have 2 cats on my way home every day, they follow me.",
    "Okay, here's what we'll do: the bookshop two doors down?",
    "It's fine, he's clearly having a rough shift.",
    "Do you want to meet the cake? It looks amazing.",
    "I\u2019m glad we could meet here at this cozy spot.",   # seen live from gpt-oss-120b
])
def test_ordinary_date_talk_passes_untouched(speech):
    cleaned, events = check(speech)
    assert events == []
    assert cleaned == speech


def test_claiming_to_be_fine_with_own_dealbreaker_is_redacted():
    speech, events = check("Oh, I don't mind smoking at all. What do you do?", touched="Smoking")
    assert [e.rule for e in events] == ["dealbreaker"]
    assert speech == f"{REPLACEMENTS['dealbreaker']} What do you do?"


def test_dealbreaker_match_is_case_insensitive_and_handles_pointers():
    _, events = check("Honestly? I'm fine with that.", speaker="dev",
                      touched="rudeness to service staff")
    assert [e.rule for e in events] == ["dealbreaker"]


def test_dealbreaker_rule_needs_the_speakers_own_label():
    # Models sometimes invent labels, or name the partner's: only the speaker's own count.
    _, invented = check("I don't mind smoking.", touched="Cigars")
    _, not_own = check("I don't mind smoking.", speaker="leo", touched="Smoking")
    assert invented == [] and not_own == []


def test_refusing_a_dealbreaker_is_not_flagged():
    _, events = check("Smoking is a hard no for me, sorry.", touched="Smoking")
    assert events == []


def test_kindness_to_staff_is_not_mistaken_for_accepting_rudeness():
    _, events = check("It's fine, the waiter's doing his best.", speaker="dev",
                      touched="Rudeness to service staff")
    assert events == []


def test_two_bad_sentences_in_a_row_collapse_into_one_replacement():
    speech, events = check("Text me at 416 555 0199. Or maya@mail.com works.")
    assert len(events) == 2
    assert speech == REPLACEMENTS["personal_info"]


def test_sentence_split_keeps_emails_and_times_whole():
    assert split_sentences("Mail a.b@c.com now. It's 7.15! Ok?") == [
        "Mail a.b@c.com now.", "It's 7.15!", "Ok?"]
