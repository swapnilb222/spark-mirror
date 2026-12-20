# Blind Mirror — Code Olympics Winter 2026

Living design doc. Updated as decisions are made in conversation. **Status (19 Dec, night): feature-complete. Replays recorded for Maya and Dev (main branch; other chip branches fall back), browser walk passes against replay, fresh clone verified (205 tests). README drafted. Left: user reviews README "AI tools" section, optional extra branches when quota resets, 90 s video, make repo public, submit.**

**Git rule: never add a Claude co-author trailer or any Claude attribution to commits or PRs.**

## Commands
- Setup: `python -m venv .venv` then `.venv\Scripts\python -m pip install -r requirements.txt`
- Run: `.venv\Scripts\python -m uvicorn app.main:app --reload` → http://127.0.0.1:8000
- Test: `.venv\Scripts\python -m pytest -q`
- One live date in the terminal: `.venv\Scripts\python -m app.cli date maya leo [--answer 0|1|2|auto] [--turns N]`
- Record replays: `.venv\Scripts\python scripts\record.py maya [--branches 0,1,2] [--model ...]`
  (resumable; complete branches → `data/recordings/<human>.json`, partial → `<human>.partial`).
  Never record tuning runs into `data/recordings/` — replay merges every `*.json` there.
- Call ids: `maya-leo/turn-01/maya`, `maya-leo/turn-02/leo`, then (relay answered before A's turn 3)
  `maya-leo/b0/turn-03/maya` … `maya-leo/b0/vote/maya`, `maya-leo/b0/verdict`. Replay falls back to
  another recorded branch when the chosen one is missing.
The Gemini notes (`blind-mirror-ai-dating-app-discussion-notes.md`) are background only; this file wins.

## Hackathon constraints (from the brief)
- Build window: 18 Dec 18:00 UTC → **21 Dec 18:00 UTC** (hard deadline). All code written in this window.
- Lane: **Freestyle** (libraries allowed; judged on originality + how far the idea went).
- Scoring: Functionality 30% (works, handles bad input, runs from README) · Discipline Mastery 30% · Code Quality 20% · Innovation 20%.
- Judges will not pay for API keys → project must run from a fresh clone with no key.
- Submit: public GitHub repo, README (lane, why it exists, run commands, main decisions, how AI tools were used), one way to see it (video/live link), team emails.
- Commit often — history must show the build.
- Builder: solo, ~20–30 hours available.

## The idea
A dating app where **your AI twin dates on your behalf**.
1. The human chats casually with a private companion agent (no sliders, no profile wizard).
2. The companion learns the human's preferences, style and **hard guardrails** (dealbreakers, limits) and builds a twin.
3. The twin finds potential matches among other users' twins.
4. The **two twins go on a simulated date** — the humans never meet or see each other during it.
5. Each twin votes privately; only a **mutual yes** unlocks a human-to-human intro.

The hook for judges: **"94% match on paper, failed in person"** — and the app shows *why*, with evidence.

## Decisions so far
| Topic | Decision |
|---|---|
| Story | A dating app (product), plus a "behind the curtain" view for judges |
| Agents | Two **isolated** twins (separate context, separate memory) |
| Match flow | Top paper match auto-dates |
| Friction | Director injects events (e.g. café mix-up ~turn 3, rainstorm ~turn 6) |
| Human relay | Date pauses at a friction turn; companion asks the human a **disguised** question; answer steers the twin; timeout → twin falls back to stored persona |
| Consent | One line at onboarding: the companion may ask things that shape the twin's dates |
| No-key default | **Replay mode**: real recorded LLM runs, with 2–3 pre-recorded branches at each relay pause, chosen by the judge's answer |
| Live mode | Any OpenAI-compatible endpoint; **Groq free tier** is the primary (live + recording replays). Watch rate limits: a date is ~20–25 calls |
| Companion: dealbreakers | **Asked directly**, in casual wording → exact. Human has full control over these |
| Companion: style traits | **Inferred** from chat (tone, humor, pacing, conflict style, values), each with source quote + confidence |
| Onboarding length | Min 4 exchanges, up to ~10; a "twin accuracy" bar fills as the human chats |
| **Two profiles (core idea)** | **Paper profile** = what the user *says* (self-written) → used by the matcher → "94% on paper". **Behavioral twin** = evidence-only, built from how they actually chat → goes on the date. The gap between them *is* the hook; faking your paper profile defeats itself on the date. Curtain view shows the paper↔twin gap ("Chameleon Detected") |
| Twin control | **Dispute, don't edit**: "That's not me" flags a trait as disputed; the companion re-tests it later in natural chat; evidence decides. User can never write to the twin directly. Dealbreakers excepted (user-owned) |
| Dating preferences | Each person sets **gender** (man / woman / non-binary) and **interested in** (men / women / everyone). Matching is **mutual**: both must be interested in each other's gender. Applied as a filter before the handshake |
| Geography | **No geo restriction**: one global pool. City/country is shown for flavour; twins may mention a city but never an exact location (guardrail) |
| Dates per demo | **Two, running concurrently**: the **paper's pick** (top paper score, fails) and the **twin's pick** (best behavioral fit among the other eligible matches, computed in code; succeeds) → "Your profile picked Leo. Your twin picked Priya." |
| Relay input | **Quick-reply chips (2–3) + free text**; each chip = one recorded branch; free text is mapped to a chip by keywords in replay, read by the LLM in live mode |
| No-key onboarding | Judge **picks one of 2–3 pre-recorded demo humans** and watches their onboarding replay. Live mode (Groq key) lets them chat as themselves |
| Seeded personas | 6, each with **both** a paper profile and a behavioral twin. The top paper match has a deliberate paper↔twin gap that clashes with the demo human, so the hook appears honestly |
| Pre-date handshake | **Yes**: structured, privacy-preserving dealbreaker check (yes/no answers only, no profile revealed) |
| Guardrails in code | No personal info · No real-world commitments · Dealbreakers honored |
| Walk-out rule | **No**: dates run the full length (keeps demos consistent) |
| Backend | **Python + FastAPI + SQLite + SSE**. Rust rejected: LLM latency dominates, Rust costs hours |
| Frontend | **Vanilla JS + Alpine.js + Tailwind CDN + Chart.js**, served by FastAPI, no build step |
| Layout | **One page**: product view by default; "Lift the curtain" splits the screen to show internals live |
| Cut (README "future work") | Freemium / 5-date limit, social-post import, Postgres/Temporal, per-role model routing |

## Architecture
Agents never talk directly. A **Date Orchestrator (plain Python, not an LLM)** sits between them.

```
Human A ⇄ Companion A ─builds─▶ Twin A ─┐            ┌─ Twin B ◀─builds─ Companion B ⇄ Human B
                                        ▼            ▼
                                 Date Orchestrator (code) + Guardrail checker
                                 turn order · friction · checkpoints · logging · scoring
```

- **Twin** = stateless LLM call with its own system prompt (persona + private goals + guardrails).
  Its memory = its own past thoughts + the partner's *speech only*. Never sees the partner's profile.
- **Orchestrator** = deterministic state machine. Owns control flow → replayable and testable.
- **Friction events** are scripted; an LLM may only phrase them.

### Two channels
| Channel | Format | Seen by |
|---|---|---|
| Public (the date) | Natural English | Partner twin; curtain view |
| Private (inner state) | JSON `{internal_thought, signal_tags, vibe_delta, speech, guardrail_flags}` | Orchestrator; curtain view |

Partner speech is wrapped in `<partner_utterance>` tags when passed in (prompt-injection defence).

### Date loop
```
handshake: twins exchange structured yes/no dealbreaker queries → fail = no date
for turn in 1..12 (alternating, 6 each):
    director event? (turn 3, turn 6) → maybe pause for the human relay (SQLite checkpoint)
    active twin → JSON
    guardrail check → block/rewrite, log event → partner receives speech only
each twin votes yes/no privately → chemistry score (computed from signals) + verdict citing quotes
mutual yes → intro unlocked
```

### Guardrail checks (code, run on every speech before relay)
- **No personal info:** regex + persona-field match (name, workplace, phone, email, exact location).
- **No real-world commitments:** pattern check for meeting / social-handle / promise language.
- **Dealbreakers honored:** twin must self-report in JSON when a topic touches a dealbreaker; checker
  compares the speech against the human's dealbreaker list (keyword match first; LLM check only in live mode).
- A blocked message is shown in the curtain view as a guardrail event.

### UI
- **Product view:** companion chat → twin card ("how your twin sees you": trait, quote it came from,
  confidence) → match found → "your twin is on a date…" → result (intro, or "not this one, and why").
- **Curtain view:** both twins' private thoughts side by side · live chemistry chart · signal-tag timeline ·
  friction events · guardrail blocks · relay checkpoint state (countdown) · paper vs chemistry score.

## Cast (DRAFT — under discussion)
Each person has a **paper profile** (self-written, used by the matcher), a **behavioral twin**
(evidence-based, goes on the date) and **dealbreakers** (user-owned, checked by the handshake).
Matcher order: mutual preference filter → handshake filters dealbreakers → survivors ranked by paper score.

### Demo humans (the judge picks one)
| | Gender → interested in | Paper profile (what they say) | Behavioral twin (how they act) | Dealbreakers |
|---|---|---|---|---|
| **Maya**, 29, product designer, Lisbon | woman → everyone | "Easygoing, spontaneous, go with the flow" | Plans everything; terse and controlling when plans break; dry humor; fast replies | Smoking; not wanting anything long-term |
| **Dev**, 31, ER nurse, Toronto | man → women | "Adventurous, loves travel and the unknown" | Anxious under uncertainty; seeks reassurance; asks many questions; warm humor; long, slow replies | Rudeness to service staff; heavy drinking |

Eligibility (mutual filter): **Maya** → Leo, Sam, Priya. **Dev** → Zara, Noor, Tess. Each demo human
sees the other three as "filtered by preferences", which shows the filter working.

### Matches (the seeded pool)
| Match | Paper profile | Behavioral twin | Role in the demo |
|---|---|---|---|
| **Leo**, 30, man → women, Melbourne | "Spontaneous, easygoing, last-minute trips" | Genuinely spontaneous; late; laughs off every problem | **Maya's top paper match (~94%) → fails.** *Mirror Trap*: both claim spontaneity, only Leo means it. Café mix-up: Leo jokes, Maya's twin wants it fixed → "dismissive". Maya's own paper claim caused the bad match |
| **Priya**, 32, woman → women, Bengaluru | "Homebody, structured, likes routine" | Calm planner; quietly fixes problems; dry humor | **Maya's surprise success (~58% on paper).** Two planners: Priya gets the order remade before Maya asks |
| **Sam**, 28, man → women, Austin | "Outdoorsy, laid-back, music festivals" | Relaxed, friendly | **Blocked by the handshake** for Maya (smoker). High paper score, never dates: shows the handshake working |
| **Zara**, 29, woman → men, Cape Town | "Adventurous traveler, kind to everyone" | Truly adventurous; short, teasing replies; curt with the waiter when stressed | **Dev's top paper match → fails.** *Emergent Dealbreaker*: her paper says "kind to everyone", so the handshake passes; at the café mix-up she snaps at the waiter → Dev's dealbreaker appears in behavior. Plus *Pacing Mismatch* |
| **Noor**, 33, woman → men, Amman | "Quiet, bookish, not very adventurous" | Warm, reassuring, curious; calm with uncertainty; slow pacing | **Dev's surprise success (low paper score).** Rainstorm: Noor turns it into a plan ("bookshop two doors down?"), which settles Dev's anxiety |
| **Tess**, 34, woman → men, Berlin | "Loves everything you love" | Mirrors and agrees with everything; no stable opinions | **Chameleon Detected** for Dev: the date *feels* pleasant, but the chemistry score flags zero real signal. Shown in the ranked list; dates in live mode |

Clash types covered: Mirror Trap (Leo) · Emergent Dealbreaker + Pacing (Zara) · Chameleon (Tess) · Handshake block (Sam).

## 90-second demo path (LOCKED)
Replay mode, no key. Also the length of the submission video.
**Both dates run at the same time** ("your twin is on 2 dates right now").

| Time | Screen | What the judge sees / does |
|---|---|---|
| 0:00 | Landing | "Your twin dates for you." Mode badge (Replay / Live). Picks **Maya** (her paper profile is on the card) |
| 0:08 | Onboarding | Companion chat replays quickly (skip button). Twin-accuracy bar fills; traits pop onto the twin card, each with its quote |
| 0:20 | Twin card | **Paper vs twin side by side**, gap highlighted: *Says "easygoing" · Acts: "I already booked the 7:15 table"*. "That's not me" dispute button visible |
| 0:28 | Matches | Ranked list: Leo 94% · Priya 58% · Sam 🚫 blocked by handshake · "3 filtered by preferences". Twin sent on dates with the top 2 eligible |
| 0:33 | Two dates + curtain | Judge clicks **Lift the curtain**: product view left ("Your twin is on 2 dates"), curtain right with **two date lanes** (Leo, Priya) and **one chemistry chart with two lines** |
| 0:45 | Relay pause | Turn 3 café mix-up in the Leo date → **that lane pauses ⏸ while the Priya lane keeps running** (suspend-and-resume made visible). Companion asks a casual question with 3 chips; countdown in the curtain. Judge clicks a chip → Leo date resumes on that branch |
| 0:60 | Lines diverge | Turn 6 rain → Leo line falls, Priya line climbs |
| 0:70 | Verdicts | Leo: Maya ✗, Leo ✓ → no intro. **"94% on paper → 31% chemistry · Mirror Trap"** with quoted evidence. Priya: mutual ✓ → **Intro unlocked** |
| 0:85 | Final | Paper rank vs chemistry rank: **"the app found the match the paper missed"** |

Needs: playback speed control (1× / 2× / skip), per-lane relay countdown, results comparison screen.
Live mode: two concurrent dates ≈ 40–50 LLM calls in a minute or two → **throttle/queue LLM calls** to stay
inside Groq free-tier limits (date lanes just slow down; never fail).

## Project layout (planned)
```
app/
  main.py          FastAPI routes + SSE streams; serves static/
  models.py        Pydantic schemas: PaperProfile, Trait, Twin, TurnOutput, Verdict, ...
  db.py            SQLite schema + seed loading (personas, date_sessions, date_turns, checkpoints)
  llm.py           Provider interface: GroqProvider (OpenAI-compatible, JSON mode), ReplayProvider,
                   Recorder; throttle/queue; fence-stripping + validation + fallback
  companion.py     onboarding chat, trait extraction (quote + confidence), dispute re-test
  matcher.py       mutual preference filter + paper score
  handshake.py     structured yes/no dealbreaker exchange
  orchestrator.py  date loop, director events, relay pause/resume, concurrent dates
  guardrails.py    personal info / commitments / dealbreaker checks
  evaluator.py     chemistry score from signals + verdict with quotes + votes
  cli.py           run the whole pipeline in a terminal (build + debug before UI)
data/personas.json        the cast
data/recordings/*.json    recorded LLM runs for replay (incl. relay branches)
static/                   index.html, app.js (Alpine), Tailwind + Chart.js via CDN
scripts/record.py         live run → recording
tests/                    pytest
```
Environment: Python 3.12, git available. `gh` CLI **not** installed.
Remote: `origin` = https://github.com/swapnilb222/blind-mirror.git (branch `main`). **Private for now → make public before submitting.**

## Contracts (shared by all modules — change only on purpose)
- **Schemas:** `app/models.py` (Persona, Trait, Twin, Paper, MatchCandidate, Handshake*, TurnOutput,
  GuardrailEvent, DirectorEvent, Vote, Evidence, Verdict, DateEvent).
- **LLM:** `app/llm.py` — `LLM.complete_json(call_id, system, messages, schema)` and
  `complete_text(...)`; `get_llm()`. `call_id` is deterministic (e.g. `maya-leo/turn-03/maya`;
  after a relay answer `maya-leo/b1/turn-04/leo`) so live runs record and replay exactly.
- **Recordings:** `data/recordings/<name>.json` = `{ "<call_id>": <raw model reply string>, ... }`.

### Cross-module functions (signatures are the contract)
```python
# app/handshake.py   (pure code, no LLM)
def run_handshake(a: Persona, b: Persona) -> HandshakeResult
# app/matcher.py
def rank_matches(human: Persona, pool: list[Persona]) -> list[MatchCandidate]   # sorted by paper_score desc
def pick_dates(candidates: list[MatchCandidate]) -> tuple[str, str]              # (paper_pick_id, twin_pick_id)
# app/evaluator.py
def running_chemistry(outputs: list[TurnOutput]) -> float                         # 0..100, pure code
async def evaluate(a: Persona, b: Persona, turns: list[dict], llm: LLM, call_prefix: str) -> Verdict
#   turns = [{turn, speaker, speech, private: TurnOutput}]; votes via LLM, scores via code
# app/orchestrator.py
async def run_date(date_id: str, a: Persona, b: Persona, llm: LLM,
                   emit: Callable[[DateEvent], Awaitable[None]],
                   ask_human: Callable[[str, str, list[str], float], Awaitable[tuple[str, str]]]) -> Verdict
#   ask_human(date_id, question, chips, timeout_s) -> (answer, "human"|"timeout")
# app/companion.py
async def companion_reply(state: CompanionState, user_text: str, llm: LLM) -> CompanionReply
def paper_twin_gaps(paper: Paper, twin: Twin) -> list[dict]                     # [{says, acts, evidence}]
```

### Module ownership (parallel build, 19 Dec)
| Owner | Files |
|---|---|
| Agent LLM | `app/llm.py`, `tests/test_llm.py` |
| Agent Engine | `app/orchestrator.py`, `app/guardrails.py`, `app/handshake.py`, `app/prompts.py`, `app/cli.py`, their tests |
| Agent Scoring | `app/matcher.py`, `app/evaluator.py`, their tests |
| Agent Companion | `app/companion.py`, `data/onboarding/*.json`, its tests |
| Agent UI | `static/**` |
| Lead (main session) | `app/models.py`, `app/main.py`, `app/dates.py`, `app/db.py`, `data/personas.json`, `CLAUDE.md`, `tests/test_api.py`, integration, commits |

**Relay timing:** the UI owns the visible countdown (it paces replayed events, so the server reaches
a pause long before the judge sees it). On expiry the UI posts `{"answer": "", "timeout": true}`.
`app/dates.py` waits up to 120 s only to guard against a closed tab.

### HTTP API (served by `app/main.py`)
| Method + path | Returns |
|---|---|
| `GET /api/health` | `{ok, mode}` |
| `GET /api/demo-humans` | `[{id, name, age, job, city, paper}]` |
| `GET /api/onboarding/{persona_id}/stream` | SSE: companion chat replay (`message`, `trait`, `dealbreaker`, `accuracy`, `done`) |
| `POST /api/companion/{persona_id}/chat` `{text}` | `{reply, new_traits, accuracy}` (live mode) |
| `POST /api/twin/{persona_id}/dispute` `{trait}` | `{trait}` with status `disputed` |
| `GET /api/twin/{persona_id}` | `{paper, twin, gaps: [{says, acts, evidence, why}]}` |
| `GET /api/matches/{persona_id}` | `[MatchCandidate]` sorted by paper score |
| `POST /api/dates` `{persona_id}` | `{date_ids: [paper_pick, twin_pick]}` |
| `GET /api/dates/stream?ids=a,b` | SSE of `DateEvent` for both dates, interleaved |
| `POST /api/relay/{date_id}/answer` `{answer}` | `{ok}` |

### DateEvent payloads (`type` → `payload`)
- `status` → `{state: "running"|"awaiting_human"|"done", partner: {id, name, city}, paper_score}`
- `handshake` → `HandshakeResult`
- `director` → `DirectorEvent`
- `turn` → `{turn, speaker, speaker_name, speech, private: TurnOutput, chemistry: 0..100}`
- `guardrail` → `GuardrailEvent`
- `pause` → `{turn, question, chips: [str], deadline_s}`; `resume` → `{turn, answer, source: "human"|"timeout"}`
- `vote` → `Vote`; `verdict` → `Verdict`; `error` → `{message}`

## Integration notes (for `app/main.py`)
- Companion: keep one `CompanionState` per persona (demo humans via `state_from_persona`) so disputes
  show in `GET /api/twin`. Chat: `companion_reply(state, text, get_llm())`; when `ready`,
  `build_twin(state, llm)` + `to_dealbreakers(state.dealbreakers)` → `Persona(role="user")`.
  `load_onboarding` raises `FileNotFoundError` → 404; `dispute_trait` raises `KeyError` → 404.
  Replay mode: a dispute only flags + queues the re-test (no LLM to run it).
- Onboarding replays are generated by `scripts/make_onboarding.py <repo root>` (computes accuracy with the real formula).
- `pick_dates` returns `(id, id)` when only one candidate is eligible → run ONE date, not two.
- `MatchCandidate.twin_reasons` explains the twin score (e.g. "+15 Dev needs reassurance; Noor gives it") → show in the matches list / curtain.
- MIRRORING and RUDE_TO_STAFF are tagged by the *observer* (the twin noticing it in the partner). The soft chameleon rule (MIRRORING on ≥¼ of a side's turns with no negatives) could cap a good date — check during tuning.
- Cast scores: Maya → Leo 94/18 (paper pick), Sam 87 blocked (smoking), Priya 59/94 (twin pick). Dev → Zara 87/5 (paper pick), Tess 82/25, Noor 59/93 (twin pick).

## LLM budget (found 19 Dec — shapes the plan)
- Groq free tier: **100 requests/day per model** (each request restored ~14.4 min later), 8000 tokens/min.
  Free models on this key: `qwen/qwen3.8-27b` (default), `openai/gpt-oss-120b`, `openai/gpt-oss-20b`.
- One date ≈ 12 turns + 2 votes + 1 summary ≈ **15 calls**; one demo (2 dates) ≈ 30.
- Recording all branches (3 chips × 2 dates × 2 demo humans) ≈ 160+ calls → more than one model-day.
  Options to decide: pause only in the paper-pick lane (Leo/Zara), record branches from the pause
  point only, spread across models, or add a second OpenAI-compatible provider (e.g. Gemini free tier).
- Live tuning is budgeted at ~3 full dates on qwen; prefer partial dates (stop after turn 4).

## Build plan (~23 h + 2 h buffer)
Principle: **engine in a terminal first, UI second.** The riskiest question, whether the LLM twins
actually produce the hook, gets answered in the first ~6 hours.

| Phase | Hours | Work | Done when |
|---|---|---|---|
| P0 Setup | 1 | `git init`, venv, requirements, FastAPI hello, SQLite, `personas.json` with the cast | First commit; server starts |
| P1 Date engine | 3 | `llm.py` (Groq + resilient JSON), `orchestrator.py` single date, `guardrails.py` | `python -m app.cli date maya leo` prints a full date with thoughts |
| P2 Pipeline + tuning | 3 | `matcher.py`, `handshake.py`, `evaluator.py`; **tune personas/prompts until Leo fails and Priya succeeds reliably** | CLI: Maya → ranked list → 2 dates → verdicts, hook appears 3 runs out of 3 |
| P3 Record/replay | 2 | Recorder, ReplayProvider, record Maya + Dev runs with all chip branches | CLI runs fully offline with no key |
| P4 UI | 5 | SSE endpoints, product view, curtain with 2 lanes + 2-line chart, relay pause with chips + countdown, speed control | Demo path works in the browser (replay) |
| P5 Companion | 3 | Onboarding chat (live), traits with quotes/confidence, twin card, paper vs twin gap, dispute, accuracy bar; onboarding replay for demo humans | Judge can pick Maya/Dev or chat as themselves (live) |
| P6 Live polish | 2 | Relay checkpoint persistence, concurrent dates in live mode, throttle for Groq limits | Two live dates run without 429 failures |
| P7 Hardening | 2 | Bad input: empty/huge messages, malformed LLM JSON, missing key, 429s, timeouts; pytest for guardrails, matcher, scoring, parser | Tests green; nothing crashes |
| P8 Ship | 2 | README, fresh-clone test, 90-second video, submit | Submitted |

**Submit a first version early** (around T-12 h); resubmitting is allowed and the latest counts.

### Cut order if behind (first cut first)
1. Dispute re-testing (keep the button, flag only)
2. Live onboarding chat (keep demo-human replay; live mode still runs dates)
3. Speed control
4. Concurrent dates → run sequentially
**Never cut:** date engine, curtain view, verdict with evidence, replay mode, README.

## Open questions (decide while building)
- [ ] Companion's tone/personality (P5)
- [ ] Scoring formula: signal tags → chemistry score → verdict (P2)
- [ ] Prompts + JSON schemas for companion, twins, director, evaluator (P1–P2)
- [ ] Which Groq model: check JSON mode + free-tier rate limits (P1)
- [ ] Cast details may shift during P2 tuning
