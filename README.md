# Blind Mirror

**Your AI twin goes on the first dates for you.**

Code Olympics Winter Championship 2026 · **Discipline: Freestyle**

> A profile says you are "easygoing and spontaneous". Then the café gets your order wrong, and
> you hear yourself say *"Plans aren't suggestions, they're insurance."*
> Blind Mirror is built on that gap.

---

## Why this exists

Dating apps match people on what they **say** about themselves. People are bad at describing
themselves: they write down who they would like to be. So two profiles can be a "94% match"
and still fall apart within ten minutes of real conversation.

Blind Mirror flips it around:

1. You chat casually with a private **companion**. No sliders, no profile wizard.
2. The companion builds a **behavioral twin** of you from *how you actually talk*: every trait
   cites the sentence it came from. Your dealbreakers are the one thing it asks you directly.
3. Your twin goes on **simulated first dates** with other people's twins, while you are not there.
4. You only meet someone when **both twins privately say yes**.

The app keeps **two profiles** for everyone, on purpose:

| | Paper profile | Behavioral twin |
|---|---|---|
| Written by | you | the companion, from evidence |
| Used for | the match score ("94% on paper") | the date itself |
| Can you edit it? | yes | no: you can only dispute a trait, and new evidence decides |

The gap between them is the product. If you fake your paper profile, it gets you matched, and then
your twin, acting like the real you, shows the truth on the date. **Faking defeats itself.**

## See it

- **Video (90 s):** _link added at submission_
- **Run it yourself:** below. It needs no API key: the default mode replays real recorded runs.

What a judge sees in the demo:

1. Pick **Maya** ("easygoing, spontaneous") and watch her onboarding chat build her twin.
2. Her twin card shows the gap: *Says "easygoing" · Acts: "I already booked the 7:15 table, just in case."*
3. Matches: **Leo, 94% on paper** (the paper's pick) · **Priya, 59%** (the twin's pick) · Sam is
   blocked by the dealbreaker handshake (he smokes) · three people are filtered by preferences.
4. Her twin goes on **both dates at once**. Click **Lift the curtain** to see what the humans never
   see: both twins' private thoughts, signal tags and a live chemistry chart.
5. The café gets the order wrong. Both dates **pause**, and the companion asks Maya a casual
   question. Her answer steers her twin when the dates resume.
6. **Leo: 94% on paper → 17% chemistry, "Mirror Trap"**: they both *called* themselves
   spontaneous; only he meant it. **Priya: 59% on paper → 94% chemistry, intro unlocked.**
7. *"Your profile picked Leo. Your twin picked Priya."*

Pick **Dev** for the other story: his top paper match, Zara, says she is "kind to everyone" and
passes the handshake, then snaps at the waiter, which is Dev's dealbreaker. It never showed on any
profile; it showed in behavior ("Emergent Dealbreaker").

## Run it

Needs **Python 3.10+** (tested on 3.12). No Node, no build step, no database server.

```bash
git clone https://github.com/swapnilb222/blind-mirror.git
cd blind-mirror
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app
```

Open **http://127.0.0.1:8000**. The badge in the corner says **Replay**: the app plays back real
recorded AI runs, so it works with no key and no network for the AI part (the page loads Tailwind,
Alpine.js and Chart.js from public CDNs).

**Run the tests** (no key, no network): `python -m pytest -q`

### Live mode (optional, free)

1. Get a free key at https://console.groq.com/keys
2. `cp .env.example .env` (Windows: `copy .env.example .env`), then set `GROQ_API_KEY=...` and `MODE=live`.
3. Restart the server. Twins now date live; you can also run one date in the terminal:

```bash
python -m app.cli date maya leo            # watch a whole date, thoughts included
python -m app.cli date dev zara --turns 5  # stop after the café mix-up
```

Groq's free tier allows **100 requests a day per model** and a date takes about 15. If a limit is
hit, the date stops with a clear message instead of hanging. Any OpenAI-compatible endpoint works
(`LLM_BASE_URL`, `LLM_MODEL` in `.env`).

## How it works

```
 Human ⇄ Companion ──builds──▶ Twin A ─┐                 ┌─ Twin B (another user's twin)
                                       ▼                 ▼
                           ┌──────────────────────────────────┐
                           │ Date orchestrator (plain Python) │  turn order, friction events,
                           │ + guardrails + handshake         │  relay pause, checkpoints
                           └──────────────────────────────────┘
                                          │
                     scores computed in code ─▶ verdict + evidence ─▶ both vote privately
```

- **The twins never talk to each other directly.** The orchestrator, plain code, passes only
  *speech* across. Each twin's memory holds its own thoughts and the partner's words, never the
  partner's profile or private thoughts.
- **Two channels.** The date is natural English, because chemistry lives in tone and humor. Each
  turn also returns private JSON: a thought, signal tags (`DISMISSED`, `REASSURED`,
  `RUDE_TO_STAFF`, ...) and how the turn changed the twin's feeling. That is what the curtain shows
  and what the scores are computed from.
- **A handshake before the date.** The twins exchange yes/no answers to each other's dealbreakers
  ("Do you smoke?"). Neither side reveals its profile; an incompatible pair never dates.
- **Friction, on purpose.** At turn 3 the café brings the wrong order and the waiter waits for an
  answer; at turn 6 it starts pouring. Polite small talk tells you nothing; friction does.
- **The human relay.** At the café mix-up the date pauses (saved to SQLite as a checkpoint) and the
  companion asks the human a casual-sounding question. The answer steers the twin when the date
  resumes. No answer in time: the twin falls back on its stored personality. Onboarding tells the
  user up front that the companion may ask such questions.
- **Guardrails in code, not just prompts**, on every message before the partner sees it: no
  personal details (phone, email, socials, workplace, address), no real-world commitments ("see
  you Friday"), and a twin may never claim to be fine with its own human's dealbreaker. Blocked
  sentences show up in the curtain.

### Scoring: code decides the numbers, the LLM only talks

- **Paper score** (0-100): overlap of the *paper* profiles, self-described traits weighted most.
  That is how a profile-based app would match, and where the Mirror Trap hides.
- **Twin fit** (0-100): a small, readable rule table over the *twins*: does one side's need meet
  the other's habit? ("+15 Dev needs reassurance; Noor gives it"). It picks the second date.
- **Chemistry** (0-100): computed turn by turn from the tags and feelings in the private JSON.
- **Clash type**: deterministic rules: *Emergent Dealbreaker*, *Chameleon* (agrees with
  everything, no real signal), *Mirror Trap*, *Pacing Mismatch*.
- **Votes and the summary** are the only LLM parts. Each twin votes from its own side of the date,
  and the summary narrates numbers it is given.

## Main decisions

| Decision | Why |
|---|---|
| Python + FastAPI + SQLite, no Rust | The LLM's latency sets the speed, not the server. Python gave pydantic for the agents' JSON and the fastest iteration for one builder in 72 hours. |
| Vanilla JS + Alpine + Tailwind CDN | No build step: judges need only Python. |
| Replay mode is the default | Judges should not need a key. Recordings store the **raw** model replies, which go through the same parsing as live mode, so replay cannot drift from what really happened. |
| Two profiles, dispute instead of edit | Lets users correct their twin without being able to fake it. |
| The orchestrator is code, not an LLM | Turn order, friction, pauses and scoring are deterministic, testable and replayable. |
| Second date = the twin's pick | Matching on behavior finds people that matching on self-description misses. |
| Dealbreakers asked directly, style inferred | A guessed dealbreaker would be a broken guardrail. |
| Both dates at once, one question for both | Shows suspend-and-resume; the human is never asked the same thing twice. |

## Edge cases handled

- No API key, or a key with its quota used up: replay mode, or a clear error message on the date.
- The model returns broken JSON: fences and stray text are stripped, it gets one retry, then the
  date keeps the speech and moves on. Unknown tags are dropped and feelings are clamped to -1..1.
- A trait the model claims but the user never said: dropped (the quote must appear verbatim).
- Empty, emoji-only or very long chat messages; unknown people or traits (404s); a malformed request
  body (422).
- A browser tab closed during a pause: the date falls back to the persona after 120 s.
- A judge picks a relay answer whose branch was not recorded: replay follows a recorded branch.
- Only one eligible match: one date instead of two.

**Known limits.** In replay mode you cannot chat as yourself; that needs live mode. The free tier's
daily limit allows only a few live dates per day. The guardrails are pattern-based and can miss an
unusual phrasing. A twin built from a few messages is a sketch of a person, which is why every
trait shows its confidence and its source quote.

## Project layout

```
app/
  main.py          HTTP API + Server-Sent Events      dates.py      dates in flight, relay, SQLite
  orchestrator.py  the date loop                      prompts.py    twin prompts, friction, relay
  guardrails.py    checks on every message            handshake.py  yes/no dealbreaker exchange
  matcher.py       paper score, twin fit, picks       evaluator.py  chemistry, clash, votes
  companion.py     onboarding, traits, disputes       llm.py        live / record / replay
  models.py        shared schemas                     cli.py        run a date in the terminal
data/personas.json        the cast (2 demo humans, 6 matches)
data/onboarding/          scripted onboarding chats for the demo humans
data/recordings/          recorded model replies for replay mode
static/                   the whole frontend (index.html, app.js, styles.css)
scripts/record.py         record replays (resumable, per relay branch)
tests/                    pytest suite, offline
```

## Future work

A real user pool and live onboarding for everyone; Postgres and a durable workflow engine for
dates that pause for days; a probe router so humans are not asked too often; prompt caching and
batching to cut cost; stopping a date early when it is clearly over.

## How AI tools were used

- **Brainstorming:** the first version of the idea was talked through with Gemini; the notes from
  that conversation were the starting point for the design.
- **Design and build:** Claude Code (Claude Opus) was used throughout. It interviewed me about the
  idea, pointed out flaws, and the decisions were made together and recorded in `CLAUDE.md`. Five
  Claude agents then built separate modules in parallel against shared contracts (schemas, API,
  events), and the main session reviewed, integrated, tested and fixed their work. Product decisions
  were mine: the dating-app framing, two isolated twins, the async human relay, the
  disguised questions, global matching without distance limits, and keeping users from faking
  their twin.
- **At runtime:** Groq's free tier (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`) plays the twins and
  the companion. Every number the app shows is computed in code.
- I can explain every part of the code; the commit history shows the build within the 72 hours.
