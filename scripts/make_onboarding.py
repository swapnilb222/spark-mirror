"""Builds data/onboarding/{maya,dev}.json with accuracy values from the real accuracy formula."""
import json
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT))
from app.companion import OPENING_LINE, estimate_accuracy  # noqa: E402
from app.models import Trait  # noqa: E402

C, H = "companion", "human"

# Each human turn: (text, [traits], [dealbreakers]); companion replies interleave.
MAYA = [
    (C, OPENING_LINE.replace("Hey!", "Hey Maya!")),
    (H, "Honestly good! Work's chaotic but I'm pretty easygoing about it. I just go with the flow.", [], []),
    (C, "Love that. So what does a perfect Saturday look like for you? Total blank page?"),
    (H, "Yeah, totally spontaneous. Maybe brunch, maybe a gallery, see where the day takes me. "
        "Spontaneity is great when it's scheduled.",
     [("dry humor", "Spontaneity is great when it's scheduled.", 0.8)], []),
    (C, "Wait, was that a joke or a confession? 😄 Okay: your friends pick a new restaurant "
        "last minute tonight. What do you do?"),
    (H, "Oh I'm fine with it, whatever they want. I already booked the 7:15 table, just in case. "
        "Someone has to.",
     [("planner", "I already booked the 7:15 table, just in case.", 0.9)], []),
    (C, "You booked a table for a plan that didn't exist yet. Iconic. Quick one: anything "
        "that's an instant no for you in a person?"),
    (H, "Smoking, 100%. And people who aren't looking for anything long-term. I've done the "
        "\"let's see where it goes\" thing, it went nowhere.",
     [], ["Smoking", "Not wanting anything long-term"]),
    (C, "Noted and locked: those two are yours, and your twin will never bend on them. "
        "Now say the restaurant loses your booking. What happens?"),
    (H, "Ugh. I'd stay calm. Mostly. If it's going wrong I'd rather just fix it myself. "
        "Standing around waiting for someone else to sort it out drives me up the wall.",
     [("controlling under stress", "If it's going wrong I'd rather just fix it myself.", 0.75)], []),
    (C, "Calm, but with a clipboard. Got it. What makes someone fun to be around for you?"),
    (H, "Someone who makes me laugh, but takes things seriously when they matter. "
        "Not everything is a bit.", [], []),
    (C, "Last one for now: your ideal first date, in one line?"),
    (H, "Somewhere good, a backup place nearby, and a person who shows up on time. "
        "Very relaxed, as you can see.", [], []),
    (C, "Very relaxed. 😄 I've got a good picture of you, Maya. Your twin is ready. "
        "Fair warning: it might be a little more honest than your profile."),
]

DEV = [
    (C, OPENING_LINE.replace("Hey!", "Hey Dev!")),
    (H, "Hey! Busy, good busy. I'm an ER nurse, so the week is basically a blur of coffee and "
        "alarms. I love it though. Twelve-hour shifts make you laugh at anything. "
        "So how does this work, you just ask me stuff?",
     [("warm humor", "Twelve-hour shifts make you laugh at anything.", 0.75)], []),
    (C, "Pretty much. No forms, I promise. Your profile says you love travel and the unknown. "
        "What's the most \"unknown\" thing you've done lately?"),
    (H, "Okay so, last spring I went to Lisbon without a full itinerary, which for me is wild. "
        "I mean, I had the hotel and the first two days planned. And the airport transfer. "
        "I like adventures, I just like knowing where the bathroom is. "
        "Is that a normal amount of planning?",
     [("anxious under uncertainty",
       "I like adventures, I just like knowing where the bathroom is.", 0.85)], []),
    (C, "Extremely normal. Bathrooms are important. Quick one: anything that's an instant no "
        "for you in a person?"),
    (H, "Oh, easy. If someone's rude to a waiter or a barista, I'm done, I can't unsee it. "
        "And heavy drinking. I've patched up too many Saturday nights, I see enough chaos at work. "
        "Was that weird? Sorry, that was probably weird.",
     [("seeks reassurance", "Was that weird? Sorry, that was probably weird.", 0.8)],
     ["Rudeness to service staff", "Heavy drinking"]),
    (C, "Not weird at all, that's exactly what I needed. Both are locked; your twin won't budge "
        "on them. Now imagine your date is 20 minutes late and not answering texts. "
        "What's going on in your head?"),
    (H, "Honestly? First I assume they're fine, then I assume they got lost, then I'm "
        "wondering if they're okay. Occupational hazard. I'd text \"no rush!\" and then check "
        "my phone every 40 seconds. What would you do?", [], []),
    (C, "I'd also pretend I wasn't checking. What makes you feel at ease with someone new?"),
    (H, "When they're kind without making a show of it, like how they talk to the bus driver. "
        "And when they don't mind me asking a million questions. I like knowing people "
        "properly, you know?", [], []),
    (C, "Love that. Last one: your dream first date, in one line?"),
    (H, "Somewhere cozy, a walk if the weather's nice, and a backup plan if it rains. "
        "See? Adventurous.", [], []),
    (C, "Very adventurous. 😄 I've got a good sense of you, Dev. Your twin is ready, and it "
        "might be a little more honest than your profile, in a nice way."),
]


def build(script):
    steps, traits, exchanges, dealbreakers_answered = [], [], 0, False
    for entry in script:
        speaker, text = entry[0], entry[1]
        steps.append({"type": "message", "from": speaker, "text": text})
        if speaker != H:
            continue
        exchanges += 1
        for name, evidence, conf in entry[2]:
            assert evidence in text, evidence
            trait = {"name": name, "evidence": evidence, "confidence": conf}
            traits.append(Trait(**trait))
            steps.append({"type": "trait", "trait": trait})
        for label in entry[3]:
            dealbreakers_answered = True
            steps.append({"type": "dealbreaker", "label": label})
        steps.append({"type": "accuracy",
                      "value": estimate_accuracy(exchanges, traits, dealbreakers_answered)})
    steps.append({"type": "done"})
    return steps


out = ROOT / "data" / "onboarding"
out.mkdir(parents=True, exist_ok=True)
for name, script in (("maya", MAYA), ("dev", DEV)):
    path = out / f"{name}.json"
    path.write_text(json.dumps(build(script), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(path, "ok")
