"""Builds data/onboarding/{maya,dev}.json: the scripted onboarding replays for the demo humans.

Run from anywhere: `.venv\\Scripts\\python scripts\\make_onboarding.py .` (argument = repo root).

The companion's lines follow the same research-grounded question arc the live companion uses
(`app.companion.ARC`), and every companion question carries `question`, `reveals` and `basis`
(plus `probe` for the two behavioural probes), so the curtain can show why it was asked. Human
replies to a probe carry `noticed`: what the companion saw them do. Accuracy values come from the
real accuracy formula, and every trait's evidence is asserted to be a verbatim quote.
"""
import json
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent)
sys.path.insert(0, str(ROOT))
from app.companion import OPENING_LINE, QUESTIONS, estimate_accuracy  # noqa: E402
from app.models import Trait  # noqa: E402


def ask(text, key=None):
    """A companion line; `key` names the arc question it asks (None = no question, e.g. goodbye)."""
    return {"from": "companion", "text": text, "key": key}


def say(text, traits=(), dealbreakers=(), noticed=None):
    """A human line, with the traits / dealbreakers it reveals."""
    return {"from": "human", "text": text, "traits": list(traits),
            "dealbreakers": list(dealbreakers), "noticed": noticed}


# Maya: paper says "easygoing, spontaneous, go with the flow". Short, fast, dry replies; every
# story turns out to have a plan in it, and broken plans make her take over.
MAYA = [
    ask(OPENING_LINE.replace("Hey!", "Hey Maya!"), "into_lately"),
    say("Ceramics. Wheel class, Tuesdays at 7. Very go with the flow. Spontaneity is great "
        "when it's scheduled.",
        [("dry humor", "Spontaneity is great when it's scheduled.", 0.8)]),
    ask("A weekly slot for going with the flow. Love it. 😄 Okay, tell me about the last time "
        "a plan completely fell apart. What actually happened?", "plan_fell_apart"),
    say("Restaurant lost our booking. Everyone stood there. If it's going wrong I'd rather "
        "just fix it myself.",
        [("controlling under stress", "If it's going wrong I'd rather just fix it myself.", 0.75)]),
    ask("While everyone else stood there. Iconic. Quick one while I "
        "remember: anything that's an instant no for you in a person?", "dealbreakers"),
    say("Smoking, 100%. And people who aren't looking for anything long-term. Been there, "
        "went nowhere.",
        dealbreakers=["Smoking", "Not wanting anything long-term"]),
    ask("Noted and locked: those two are yours, and your twin will never bend on them. Last time "
        "a café got your order wrong, what did you actually do?", "cafe_order"),
    say("Told them. Nicely. Once. Then watched until it was fixed."),
    ask("Polite, with follow-through. Unrelated, but I finally finished a thing I'd been putting "
        "off for weeks. Feels amazing.", "good_news"),
    say("Nice. What was it? And what's the deadline on the next one?",
        noticed="Asked straight back, but practically: the next deadline before any celebrating."),
    ask("Ha, no next deadline, I'm savouring it. Describe a really good evening, start to "
        "finish. No wrong answers.", "good_evening"),
    say("Dinner, a walk, one drink, home by midnight. Tonight, actually. I already booked the "
        "7:15 table, just in case.",
        [("planner", "I already booked the 7:15 table, just in case.", 0.9)]),
    ask("Booked already. Of course. Hm, I think I'd do the "
        "opposite, honestly: no booking, wander until somewhere looks good. Half the fun is not "
        "knowing.", "gentle_disagreement"),
    say("Until it's 9:40 and everywhere's full. Okay but what's the backup plan? Keeping my "
        "table.",
        noticed="Held her view, with a joke. No instant agreement."),
    ask("Fair, the table stays. Last one for now: when you and someone you like disagree, what "
        "usually happens? Walk me through the last one.", "last_disagreement"),
    say("I say it straight, we sort it. Just don't laugh it off like it's nothing."),
    ask("Straight, sorted, no laughing it off. 😄 I've got a good picture of you, Maya. Your "
        "twin is ready. Fair warning: it might be a little more honest than your profile."),
]

# Dev: paper says "adventurous, loves travel and the unknown". Long, warm, question-filled
# replies; uncertainty makes him plan quietly, and he checks how he's landing.
DEV = [
    ask(OPENING_LINE.replace("Hey!", "Hey Dev!"), "into_lately"),
    say("Ha, sourdough is a real commitment! Mine is true-crime podcasts, which is a strange "
        "choice for an ER nurse, I know. Twelve-hour shifts make you laugh at anything. I listen "
        "on the drive home to wind down. Do you actually bake, or just watch?",
        [("warm humor", "Twelve-hour shifts make you laugh at anything.", 0.75)]),
    ask("Just watch. No oven, no shame. Your profile says you love travel and the unknown, so: "
        "tell me about the last time a plan completely fell apart. What actually happened?",
        "plan_fell_apart"),
    say("Okay so, last spring in Lisbon the tram broke down and my whole afternoon fell "
        "through. I mean, I had the hotel and the first two days planned. And the airport "
        "transfer. I like adventures, I just like knowing where the bathroom is. I ended up "
        "asking a café owner what to do and it was honestly the best afternoon of the trip. "
        "Is that a normal amount of planning?",
        [("anxious under uncertainty",
          "I like adventures, I just like knowing where the bathroom is.", 0.85)]),
    ask("Extremely normal. Bathrooms are important, and asking the café owner was a great move. "
        "Quick one while I remember: anything that's an instant no for you in a person?",
        "dealbreakers"),
    say("Oh, easy. If someone's rude to a waiter or a barista, I'm done, I can't unsee it. "
        "And heavy drinking. I've patched up too many Saturday nights, I see enough chaos at "
        "work. Was that weird? Sorry, that was probably weird.",
        [("seeks reassurance", "Was that weird? Sorry, that was probably weird.", 0.8)],
        ["Rudeness to service staff", "Heavy drinking"]),
    ask("Not weird at all, that's exactly what I needed. Both are locked; your twin won't budge "
        "on them. Last time a café got your order wrong, what did you actually do?",
        "cafe_order"),
    say("I drank it. 😅 It was oat milk instead of regular and the barista was clearly slammed, "
        "so I just said thanks. If it's really wrong I'll ask, but super apologetically. "
        "Nobody needs me adding to their bad shift."),
    ask("That's very kind. Unrelated, but I finally finished a thing I'd been putting off for "
        "weeks. Feels amazing.", "good_news"),
    say("Wait, that's great!! What was it? You have to tell me. Honestly, congrats, the "
        "putting-it-off-for-weeks ones feel the best when they're finally done. How are you "
        "celebrating?",
        noticed="Celebrated warmly and asked three questions about it."),
    ask("Just a very overdue tidy-up, but thank you! Okay: describe a really good evening, start "
        "to finish. No wrong answers.", "good_evening"),
    say("Somewhere cozy for dinner, a walk if the weather's nice, and a backup plan if it rains, "
        "because it always rains. Then one of those long conversations where nobody checks "
        "their phone. See? Adventurous. Is that boring?"),
    ask("Not boring at all. Hm, I think I'd skip the backup plan, honestly. Getting caught in "
        "the rain can be the best part.", "gentle_disagreement"),
    say("Ha, okay, I can see that. Getting soaked with the right person does sound kind of "
        "great. But I'd still want to know where the nearest dry place is. Maybe I just "
        "wouldn't tell them I'd checked.",
        noticed="Explored your view warmly, then kept his own, quietly. Not instant agreement."),
    ask("A secret backup plan. I respect it. Last one: when you and someone you like disagree, "
        "what usually happens? Walk me through the last one.", "last_disagreement"),
    say("Honestly, I apologise first, even when I'm not sure I'm wrong. Last time was with my "
        "sister about Mum's birthday, and I'd said sorry about four times before we'd even "
        "worked out what the problem was. I'd rather fix the feeling than win the point. "
        "Is that bad?"),
    ask("Not bad at all. 😄 I've got a good sense of you, Dev. Your twin is ready, and it might "
        "be a little more honest than your profile, in a nice way."),
]


def build(script):
    steps, traits, exchanges, dealbreakers_answered = [], [], 0, False
    for line in script:
        step = {"type": "message", "from": line["from"], "text": line["text"]}
        if line["from"] == "companion":
            if line["key"]:
                q = QUESTIONS[line["key"]]
                step.update(question=q.key, reveals=q.reveals, basis=q.basis)
                if q.probe:
                    step["probe"] = q.probe
            steps.append(step)
            continue
        if line["noticed"]:
            step["noticed"] = line["noticed"]
        steps.append(step)
        exchanges += 1
        for name, evidence, conf in line["traits"]:
            assert evidence in line["text"], evidence
            trait = {"name": name, "evidence": evidence, "confidence": conf}
            traits.append(Trait(**trait))
            steps.append({"type": "trait", "trait": trait})
        for label in line["dealbreakers"]:
            dealbreakers_answered = True
            steps.append({"type": "dealbreaker", "label": label})
        steps.append({"type": "accuracy",
                      "value": estimate_accuracy(exchanges, traits, dealbreakers_answered)})
    steps.append({"type": "done"})
    return steps


if __name__ == "__main__":
    out = ROOT / "data" / "onboarding"
    out.mkdir(parents=True, exist_ok=True)
    for name, script in (("maya", MAYA), ("dev", DEV)):
        path = out / f"{name}.json"
        path.write_text(json.dumps(build(script), indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        print(path, "ok")
