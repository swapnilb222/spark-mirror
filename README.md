# Spark Mirror

**Your AI twin goes on the first dates for you.**

Code Olympics Winter Championship 2026 · **Discipline: Freestyle**

> A profile says you are "easygoing and spontaneous". Then the café gets your order wrong, and
> you hear yourself say *"Plans aren't suggestions, they're insurance."*
> Spark Mirror is built on that gap.

---

## Why this exists

Dating apps match people on what they **say** about themselves. People are bad at describing
themselves: they write down who they would like to be. So two profiles can be a "94% match"
and still fall apart within ten minutes of real conversation.

Spark Mirror flips it around:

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

### How Spark Mirror is different

**Our goal: fewer, better first dates.** Two people are introduced only after their twins have
actually got along on a date, and only if both still want to meet once they see each other.

| | Swipe apps | AI matchmakers | Spark Mirror |
|---|---|---|---|
| You start with | photos and a bio | a conversation with an AI that gets to know you | a conversation with a companion that builds a *behavioural* twin of you |
| A match is decided by | swipes on faces, then a ranking algorithm | the AI comparing what it learned about each person | paper filters, then **a simulated date between the two twins** |
| Looks come in | first | varies | **last**: a photo gate after the date, decided by the humans |
| Distance | a radius around you | varies | **no radius by default**: one global pool; distance and moving are things *you* decide |

1. **Personality before photos.** Swipe apps lead with faces, so looks decide before anything else
   can. Here the twins date on who you are; photos appear only after both twins say yes, and the
   AI never rates a face. That takes looks out of the *first* filter, though it doesn't make
   anyone free of bias: see "Fairness" in the plan.
2. **No geographic wall.** The pool is global. Whether distance matters is your call, and the
   twins talk about it the way people do ("I fly to Auckland in March").
3. **We test the conversation, not just the profiles.** Matching on profiles, even profiles an AI
   built from a good interview, is still a first-level match made before two people have
   interacted. Research says that is exactly where prediction fails: how much one person wants
   *this particular* partner can't be predicted from traits measured beforehand (Joel, Eastwick &
   Finkel 2017). Things fall apart in the actual conversation, so Spark Mirror runs one: 18 turns,
   with friction, with both humans checking in. That is the step we add, and the demo shows it
   working: Dev's best match on traits (twin fit 95) is turned down on the date, for a reason no
   profile field asks about.
4. **Fewer, deliberate intros instead of an endless feed.** A twin goes on a handful of dates a
   week; success is a second date, not time spent in the app.

### Grounded in relationship science

The design follows published research, summarised with citations in [`docs/research.md`](docs/research.md):

- **Why paper matching fails.** Stated preferences barely predict who people actually want after
  meeting them (Eastwick & Finkel 2008), and 100+ pre-date traits could not predict pair-specific
  desire in speed dating (Joel, Eastwick & Finkel 2017). Spark Mirror keeps the paper score only as
  the contrast, and uses it for nothing but hard filters.
- **What sparks chemistry.** Feeling understood (perceived responsiveness; Reis & Shaver 1988),
  follow-up questions (Huang et al. 2017), reciprocal self-disclosure that deepens step by step
  (Aron et al. 1997; Sprecher et al. 2013), shared laughter and repair after friction. These are
  the twins' signal tags, and the date's 18 turns run through three scenes: a café (the order goes
  wrong), a walk in the rain, and somewhere quiet where something personal comes up.
- **Measured in code, not by an LLM.** Language style matching (Ireland et al. 2011), follow-up
  rate, disclosure reciprocity, turn balance and repair success are computed from the transcript
  and shown in a "Why this score" breakdown.
- **How the mirror is built.** The companion asks about what you *did* ("the last time a plan fell
  apart, what did you do?") rather than what you *are*, because past behaviour predicts better
  than self-description (Taylor & Small 2002; Vazire 2010). It also runs two quiet behavioural
  probes: it shares its own good news (do you celebrate or move on?) and gently disagrees with you
  (do you hold your view or agree instantly?).
- **What twins can't know**, and the app says so: physical attraction and real-time reply speed
  matter a lot in real first meetings, so the twin is a **filter and a rehearsal, never a proxy**.
  Humans meet only after a mutual yes, as themselves.

## See it

- **Video (90 s):** [docs/spark-mirror-demo.mp4](docs/spark-mirror-demo.mp4): the Maya demo, start to finish, in replay mode.
- **Run it yourself:** below. It needs no API key: the default mode replays real recorded runs.

What a judge sees in the demo:

1. Pick **Maya** ("easygoing, spontaneous") and watch her onboarding chat build her twin.
2. Her twin card shows the gap: *Says "easygoing" · Acts: "I already booked the 7:15 table, just in case."*
3. Matches, **with no names**: nobody is identified until both sides say yes. **Match A, 94% on
   paper** (the paper's pick) · **Match C, 59%** (the twin's pick) · Match B is blocked by the
   dealbreaker handshake, without saying which dealbreaker · three people are filtered by preferences.
4. Her twin goes on **both dates at once**: three scenes, 18 turns (a café, a walk in the rain,
   somewhere quiet). The product view shows only progress. Click **Lift the curtain** for the
   demo-only view: both twins' private thoughts, signal tags and a live chemistry chart.
5. **Four check-ins, and her twin asks when it's unsure.** At the café mix-up, the rain and the
   quiet moment, the companion asks Maya a casual question and her answer steers her twin; the other
   person's human is asked too. Once, when the date touches something her twin doesn't know about
   her, it quietly checks with her through the companion (*"Do you ever think about having kids
   someday?"*) and uses the answer on its next turn. In the product view these are just messages
   from her companion: no "date paused", no "checkpoint 2 of 4". The curtain shows what's behind them. After the
   goodbye she is asked directly: *"After tonight, would you want to meet them?"* A human's "no"
   always wins over the twins.
6. **Match A fails: "Mirror Trap"**: they both *called* themselves spontaneous; only he meant it.
   She sees only her own twin's side of it, never his words. **Match C: mutual yes from the twins.**
   Now, and only now, Maya sees his photo with the date summary, still without a name, and decides.
   Both say yes: **"It's a match: meet Pranav"**, and only now can she read the date.
7. *"Your profile picked Match A. Your twin picked Pranav."*

Pick **Dev** for the story that shows why the date has to happen at all. Both his matches pass
every check before the date, and both fail it:

- **His paper pick, Zara**, passes the handshake ("kind to everyone"), then snaps at the waiter:
  his dealbreaker, visible only in behaviour (*Emergent Dealbreaker*).
- **His twin's pick, Clara**, is the best match on twin traits (warm, curious, same pace, she gives
  the reassurance he needs: twin fit 95). The date goes well. Then, somewhere quiet, they open
  up: he leaves for two years of travel nursing in Auckland in March, and she has just got the keys
  to a flat near her family in Dublin. Neither does long distance. Both twins say no
  (*Hidden Values Clash*). No profile field, dealbreaker or trait rule could have seen it.

### Why simulate the date at all?

If twins could simply be matched on their traits, the date would add nothing. Research says they
can't: in speed dating, how much one person wants *this particular* partner was unpredictable from
100+ traits and preferences measured beforehand (Joel, Eastwick & Finkel 2017), and that
pair-specific part is what predicts later dating. It only shows up in how two people respond to each
other, so Spark Mirror runs the interaction, under friction, with both humans checking in. And the
twin is only as good as its evidence: agents built from rich interviews track real people far
better than ones built from a profile (Park et al. 2024), which is why the companion asks about what
you *did*, not what you *are*.

The demo makes the point with its own numbers: a formula over the twins' traits (twin fit) picks
Clara for Dev at 95, and the date still filters her out.

## Run it

Needs **Python 3.10+** (tested on 3.12). No Node, no build step, no database server.

```bash
git clone https://github.com/swapnilb222/spark-mirror.git
cd spark-mirror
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

Groq's free tier allows **100 requests a day per model** and a date takes about 21. If a limit is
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
  turn also returns private JSON: a thought, signal tags (`FELT_UNDERSTOOD`,
  `FOLLOW_UP_QUESTION`, `DISMISSED`, `RUDE_TO_STAFF`, ...; tags about the partner are emitted by the
  one who felt them, so a twin can't award itself virtue) and how the turn changed the twin's feeling. That is what the curtain shows
  and what the scores are computed from.
- **A handshake before the date.** The twins exchange yes/no answers to each other's dealbreakers
  ("Do you smoke?"). Neither side reveals its profile; an incompatible pair never dates.
- **Three scenes, friction on purpose.** Turn 3: the café brings the wrong order. Turn 7: on the
  walk, it starts pouring. Turn 13: a quiet corner where something personal comes up. Polite small
  talk tells you nothing; friction and vulnerability do. Earlier scenes are compressed in code so
  every prompt stays small.
- **Humans in the loop, on both sides.** At each of those moments the date pauses (saved to
  SQLite) and the companion asks each human a casual-sounding question; the answer steers their
  twin. After the goodbye each human is asked directly whether they want to meet. No answer in
  time: the twin falls back on its stored personality. Onboarding says up front that the companion
  may ask such questions.
- **Dates that sound like people.** Twins talk in short spoken turns, react before adding their
  own thing, don't interview each other, and each keeps a private read on who the other really is
  from what they *do* (shown in the curtain).
- **The twin checks in with its human.** A twin built from a ten-minute chat has gaps. When the
  date touches one (kids, moving, money, faith), it asks its human one casual question through the
  companion, never mentioning the date, and uses the answer. At most two per date, only on turns
  the code allows. Every answer is something the companion learned: the twin card lists it, and a
  signed-up user's twin keeps it for the next date. (The shared demo humans never store answers,
  so one visitor's answers can't reach the next.)
- **Long-term or short-term, both welcome.** Each profile says what the person is looking for
  (long-term, short-term, or open to either). Long-term and short-term are never matched; open fits
  both. Short-term is a goal like any other. The goal also shapes the date: a long-term
  twin is curious about ordinary weeks, family and the next few years; a short-term twin stays in
  the present (fun, the spark) and is honest that it isn't after anything serious
  (`GOAL_FOCUS` in `app/prompts.py`).
- **Privacy by default.** Before a mutual yes the server sends the browser aliases only ("Match A")
  and opaque ids: no name, job, city, picture or which dealbreaker failed, and the partner's name is
  masked in every line (`app/privacy.py`). The conversation can be read only after a match.
- **Faces: a photo gate, decided by humans.** Looks matter a lot at a first meeting, and about half
  of finding a face attractive is private taste, so no model can judge it for you. The AI never
  rates faces. After the twins' mutual yes, each human sees the other's photo and the date summary,
  still without a name, and says yes or no. Only a mutual yes reveals who it is; no answer is a no.
- **Real accounts, done carefully.** Sign up (18+, explicit consent), scrypt-hashed passwords,
  HttpOnly SameSite session cookies (only a hash of the token is stored), a CSRF header, rate limits,
  photos re-encoded on upload so EXIF and GPS data are stripped and served only to their owner (or
  to a match at the photo gate), and account deletion that removes everything. Selfie verification
  sits behind a provider interface; the bundled verifier is a **demo stub, labelled as such**: it
  checks for a real image and does no face matching (production uses a liveness vendor: see the plan).
- **Guardrails in code, not just prompts**, on every message before the partner sees it: no
  personal details (phone, email, socials, workplace, address), no real-world commitments ("see
  you Friday"), and a twin may never claim to be fine with its own human's dealbreaker. Blocked
  sentences show up in the curtain.

### Scoring: code decides the numbers, the LLM only talks

- **Paper score** (0-100): overlap of the *paper* profiles, self-described traits weighted most.
  That is how a profile-based app would match, and where the Mirror Trap hides.
- **Twin fit** (0-100): a small, readable rule table over the *twins*: does one side's need meet
  the other's habit? ("+15 Dev needs reassurance; Noor gives it"). It picks the second date.
- **Chemistry** (0-100): the chart is computed turn by turn from the tags and feelings in the
  private JSON. The final score blends that (48%) with both humans' check-in answers (20%) and
  transcript metrics: responsiveness (12%), disclosure reciprocity (8%), repair after the three
  friction moments (8%) and style matching (4%).
- **The introduction** needs a mutual yes from the twins, no human saying "no" at the last
  check-in, and no dealbreaker showing up in behaviour.
- **Clash type**: deterministic rules: *Emergent Dealbreaker*, *Chameleon* (agrees with
  everything, no real signal), *Anxiety Spiral* (both wait to be reassured, nobody makes a plan),
  *Mirror Trap*, *Hidden Values Clash* (life plans pull apart, with no shared claim behind it),
  *Pacing Mismatch*.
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
| Privacy before a match, enforced on the server | The whole point is that you only meet, or even learn who someone is, after a mutual yes. Hiding names in the page isn't enough; the browser never receives them. |
| The twin asks its own human mid-date, disguised as a companion message | A twin is only as good as what it knows. Asking at the moment it matters gets a better answer than any profile question, and the human isn't pulled out of their evening by "your date is paused". The fact isn't hidden (consent at sign-up, a "picked up lately" list on the twin card); only the timing is. |
| A longer date with humans checking in on both sides | Matching twins on traits would make the date pointless; chemistry is pair-specific and shows only in the interaction, and the humans' own reactions count. |
| Faces judged by people, at a photo gate after the date | Attraction is partly private taste, so a model can't judge it, and face-rating AI carries bias and biometric-law risk. Showing the photo after the date means you see the face already knowing why your twin liked them. |
| Real accounts, verification as a labelled stub | Accounts, sessions and photo handling are built properly; real liveness checking needs a vendor, and a fake check presented as real would mislead. |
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
- No answer at the photo gate: no intro. A timeout never says yes for you.
- Uploads that aren't images, are too big, or are pixel bombs are refused; a 7th photo too.
- Wrong password: a generic error, and repeated failures are rate limited.

**Known limits.** In replay mode you can create an account, fill in your profile and upload
photos, but building your own twin (chatting with the companion) needs live mode. The free tier's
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
  metrics.py       transcript metrics (LSM, follow-ups, reciprocity, repair)
  privacy.py       aliases and masking before a match photo_gate.py faces after the date
  accounts.py      sign-up, sessions, profile, photos verification.py  selfie check (demo stub)
  images.py        upload checks, EXIF-stripping re-encode
data/personas.json        the cast (2 demo humans, 7 matches)
data/onboarding/          scripted onboarding chats for the demo humans
data/recordings/          recorded model replies for replay mode
static/                   the whole frontend (index.html, app.js, styles.css)
scripts/record.py         record replays (resumable, per relay branch)
tests/                    pytest suite, offline
docs/research.md          the relationship science behind the design, with citations
docs/full-app-plan.md     what it would take to turn the demo into a product
```

## Credits

Profile portraits: "Lorelei" by Lisa Wischofsky, generated with [DiceBear](https://www.dicebear.com),
released under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). Each cast member's
features were picked by hand and the files are bundled in `static/avatars/`, so nothing is fetched
at runtime.

## Future work

The full plan is in [`docs/full-app-plan.md`](docs/full-app-plan.md). The most important open
question is whether twin chemistry predicts *human* chemistry; the plan tests it by introducing
some users to their paper pick and others to their twin pick, and comparing who wants a second date.
Beyond that: users dating each other (today a new account dates the seeded matches); phone or
email codes and Sign in with Apple/Google; a real liveness vendor and photo moderation; Postgres and a durable workflow engine for
dates that pause for days; a probe router so humans are not asked too often; prompt caching and
batching to cut cost; stopping a date early when it is clearly over.

## How AI tools were used

- **Design and build:** Claude Code (Claude Opus) was used throughout. It interviewed me about the
  idea, pointed out flaws, and the decisions were made together and kept in a living design doc. Five
  Claude agents then built separate modules in parallel against shared contracts (schemas, API,
  events), and the main session reviewed, integrated, tested and fixed their work. Product decisions
  were mine: the dating-app framing, two isolated twins, the async human relay, the
  disguised questions, global matching without distance limits, and keeping users from faking
  their twin.
- **At runtime:** Groq's free tier (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`) plays the twins and
  the companion. Every number the app shows is computed in code.
- The commit history shows the build within the 72 hours.
