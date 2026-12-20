# Spark Mirror: plan for the full app

The hackathon build is a demo: two scripted humans, six seeded matches, recorded dates (each an 18-turn, three-scene date with four human checkpoints). This doc
describes what it would take to make Spark Mirror a real product, and what stays the same.
Research references point to [`research.md`](research.md).

## 1. What the demo proves, and what it doesn't

| Proven in the demo | Not proven yet |
|---|---|
| A companion chat can build a behavioural twin with quoted evidence (`companion.py`) | That the twin behaves like the person with *real* users, over time |
| Two isolated twins can hold a three-scene, 18-turn first date (café, walk in the rain, somewhere quiet) whose friction moments reveal character, and a match with top twin-fit can still fail it (Anxiety Spiral) | That twin chemistry predicts *human* chemistry (the core bet, §6) |
| Code can score a conversation with research-grounded signals and metrics | Calibration of those weights on real outcomes |
| A pre-date handshake and alias-only privacy layer can check dealbreakers without identifying anyone before a mutual yes | Scale: thousands of users, cost per simulated date |
| "Paper vs twin" makes the failure of self-description visible | Retention, trust, willingness to pay |

The research is clear that self-reported preferences barely predict who people end up wanting
(Eastwick & Finkel 2008; Joel, Eastwick & Finkel 2017), which is the product's reason to exist. It
is equally clear that the strongest predictors of first-meeting attraction (physical attraction,
real-time responsiveness, reply speed) can't be simulated by twins (research §4). So the full app
uses twins as a **filter and a rehearsal, never a proxy** ("rehearsal, not proxy"): the twin
rehearses the first date, and humans decide everything that matters.

Why simulate the date at all, if twins are matched on traits? Desire is largely pair-specific and
not predictable from pre-date traits (Joel, Eastwick & Finkel 2017). Agents built from interviews
track people far better than trait-based ones (Park et al. 2024, arXiv 2411.10109). So the date
adds information the traits can't, and both humans feed it through checkpoints (§7).

## 2. Product principles (carried over from the demo)
1. **Twins rehearse, humans meet.** A twin never talks to a human, never commits to anything, and
   never reveals personal details (guardrails in code).
2. **Behaviour beats self-description.** The paper profile is shown as contrast, not used to rank.
3. **Dispute, don't edit.** Users can flag a trait as wrong; the companion re-tests it. Only
   dealbreakers are user-owned. This keeps people from faking their twin.
4. **Every number has evidence.** Chemistry scores come with the quotes that produced them.
5. **One introduction worth making beats many matches.** Curated intros, one at a time.

## 3. User journey (full app)
1. **Sign up, verify, consent.** Phone and photo verification; age 18+; one-screen consent that
   explains the twin, what it learns, and that it never contacts anyone.
2. **Build the mirror (≈ 10 minutes, then ongoing).** Companion chat using the research-grounded
   question arc (research §3e): past behaviour over self-description, two behavioural probes,
   dealbreakers asked directly. Optional voice later. Accuracy bar fills; the twin card shows each
   trait with its quote and confidence.
3. **Hard filters.** Orientation (mutual), age range, relationship goal, distance band (the demo is
   global; a real product needs a distance setting), dealbreaker handshake.
4. **Overnight rehearsals.** For each user, the twin goes on simulated dates with a shortlist of
   candidates (§5). Candidates appear only as aliases ("Match A"). The user answers up to four
   checkpoints per date (§7).
5. **One introduction.** Only on a mutual twin yes, no emergent dealbreaker, and no "No, not for
   me" from either human at the final checkpoint. The intro card
   says why: three quotes from the rehearsal, one thing to watch, one opener taken from the date.
6. **Humans decide.** Names, photos and the date transcript unlock only now, after the mutual
   match. Each human can accept or pass.
   Accept on both sides opens a chat.
7. **Feedback closes the loop.** After a real date: "Was your twin right about you?" and "Would you
   see them again?" Answers recalibrate the twin and the scoring weights (§6).

## 4. Architecture
```
Mobile/web client ── API (FastAPI) ── Postgres (users, twins, traits, evidence, dates, verdicts)
                          │
                          ├── Companion service (chat, trait extraction, dispute re-tests)
                          ├── Matching service (filters → handshake → candidate shortlist)
                          ├── Rehearsal workers (orchestrator + guardrails + scoring), queue-driven
                          └── LLM gateway (provider routing, rate limits, cost caps, record/replay)
```
- **Keep from the demo:** the orchestrator as a deterministic state machine, the two-channel turn
  format, guardrails in code, scoring in code, record/replay for testing and audits, call ids.
- **Change:** SQLite → Postgres; in-process tasks → a job queue (rehearsals are batch work, run
  overnight); single provider → an LLM gateway with per-role model routing (a small model for
  twin turns, a stronger one for votes and summaries); SSE stays for the live "watch your twin" view.
- **Twin memory:** today a twin is a persona prompt. In the full app it becomes a versioned record:
  traits with evidence, confidence, dispute history, and feedback from real dates. Every rehearsal
  stores which twin version ran it.

## 5. Matching at scale
Simulating every pair is impossible (N² dates × ~15 LLM calls). The funnel:

| Stage | Method | Cost |
|---|---|---|
| Hard filters | SQL: mutual orientation, age, goal, distance | ~0 |
| Handshake | Structured yes/no dealbreaker check (as in the demo) | ~0 |
| Shortlist | Twin-fit rules + embedding similarity of *behavioural* traits (not paper), plus exploration (research §3d: similarity predicts little, so keep some diversity) | cheap |
| Rehearsal | Full 18-turn, three-scene simulated date, top ~5 candidates per user per week | ~21 calls each |
| Introduction | Mutual twin yes + chemistry threshold; one intro at a time | — |

Rough cost (an assumption to check against real prices): a rehearsal is ~35k tokens, so at
small-open-model prices of roughly $0.10–0.50 per 1M tokens it costs about a cent or less. Five a
week per user would fit a free tier.

## 6. Does twin chemistry predict human chemistry? (the core bet)
The demo can't answer this; the full app must measure it before claiming it.
- **Outcome data:** intro accepted by both, first-date happened, "would see again" (both sides).
- **Experiment:** for a cohort, alternate introductions from the paper pick and the twin pick
  (the demo's two dates, for real). Compare mutual "would see again" rates.
- **Calibration:** learn the tag weights and metric weights (research §3f) from outcomes instead
  of hand-setting them; re-check that LSM and follow-up rates still predict once LLM style
  convergence is accounted for (research §3c caveat).
- **Twin fidelity:** after real dates, ask "Would you have said what your twin said?" on two quoted
  moments. Low fidelity lowers that twin's confidence and triggers companion re-tests.
- **Fairness checks:** results by orientation, gender, age and language. The research base is
  mostly US students at heterosexual events (research §4); same-gender dating is unvalidated.

## 7. Checkpoints and privacy in the full app
**Checkpoints.** The demo pauses the date and asks both humans four questions: c1 the café
mix-up, c2 the rain, c3 the deeper moment, c4 after the goodbye ("Would you want to meet them?":
Yes, curious / Maybe / No, not for me). The full app makes this real and asynchronous:
- Rehearsals run as jobs. At a checkpoint the job parks and the human gets a push notification with
  one casual question and 2-3 quick replies.
- Each checkpoint has a timeout. If it expires, the twin answers from the stored persona and the
  record says so (`timeout`, not `human`).
- Both sides answer independently. Answers steer the twin and are a scored component (composite:
  signals .48, humans .20, responsiveness .12, reciprocity .08, repair .08, style .04).
- A human "No" at c4 blocks the intro, whatever the twins voted.

**Privacy before a match.** Nobody is identified until a mutual yes. Users see aliases ("Match A"),
opaque ids, an age band, and a generic dealbreaker reason. No name, job, city or exact age.
Partner names are masked in all text the browser receives.

**Transcript unlock.** The conversation is disclosed only after a mutual match, together with a
`reveal` event. A failed date shows a user only their own twin's side and the scores. The curtain
(internals view) stays a demo and developer tool. It is not a production feature.

**Audit log.** Every checkpoint question, answer, source (human or timeout), unlock and reveal is
logged with the twin version and call ids. Users can see who saw what and when.

## 8. Trust, safety and privacy
- **Consent and transparency:** users see every trait, its quote, and why it was inferred.
- **Data:** chat transcripts encrypted at rest; delete account = delete transcripts, twin and
  rehearsals; no selling or training on user data without opt-in.
- **No proxying:** twins can't message humans, set up meetings or share contact details
  (`no_commitments` and `personal_info` guardrails, plus server-side checks on every intro).
- **Misrepresentation:** the twin is built from behaviour, so faking a paper profile doesn't help;
  photo and ID verification handle catfishing.
- **Safety at the human stage:** block/report, safe-date tips, no location sharing before both
  humans opt in.
- **Model risk:** guardrail violations logged and audited; a red-team set of adversarial personas
  (prompt injection in partner speech, attempts to extract the partner's profile) runs in CI.

## 9. Roadmap
| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Demo (now) | Replay demo, live mode, research-grounded engine | Hackathon submission |
| 1. Closed alpha (8 weeks) | 50–100 users, one city; real onboarding; weekly rehearsals; manual intro review | Twin fidelity ≥ 70% "yes, that's me"; no guardrail leaks |
| 2. Beta (3 months) | Paper-vs-twin experiment; feedback loop; Postgres + queue; mobile web | Twin picks beat paper picks on mutual "see again" |
| 3. Launch (city by city) | Voice onboarding option; learned weights; freemium (e.g. 5 rehearsals/week free) | Retention and intro-acceptance targets met |

## 10. Risks
| Risk | Mitigation |
|---|---|
| Twin chemistry doesn't predict human chemistry | The experiment in §6 decides; fall back to twins as a conversation-practice and explanation tool |
| Users find "an AI dated for me" creepy | Frame as rehearsal, not proxy; humans answer checkpoints and meet only after a mutual yes; transcripts stay hidden until then; full transparency of the twin |
| LLM agreeableness flattens every date into "nice" | Persona stability rules, chameleon detection, friction events, behavioural probes in onboarding |
| Cost spikes | Batch overnight, small models for turns, cap rehearsals per user |
| Bias in the research base | Fairness checks per group; don't claim universality |
