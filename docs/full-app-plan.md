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
6. **Personality before photos.** Matching and the twins never see a face. Photos appear only at
   the gate after the date, and only people judge them.
7. **No geographic wall.** One global pool. Distance, moving and long distance are the user's own
   preferences, not a radius the app imposes; the twins talk about them like people do.
8. **Test the interaction, not just the profiles.** Profile-level matching, even from a good AI
   interview, is decided before two people interact. The rehearsal is the step that tests it.

## 3. User journey (full app)
1. **Sign up, verify, consent.** Phone or email code, or Sign in with Apple/Google; age 18+; photos
   and a selfie check (§8); one-screen consent that explains the twin, what it learns, that it
   never contacts anyone, and that the selfie check uses biometric processing.
2. **Build the mirror (≈ 10 minutes, then ongoing).** Companion chat using the research-grounded
   question arc (research §3e): past behaviour over self-description, two behavioural probes,
   dealbreakers asked directly. Optional voice later. Accuracy bar fills; the twin card shows each
   trait with its quote and confidence.
3. **Hard filters.** Orientation (mutual), age range, relationship goal, dealbreaker handshake.
   **No distance filter by default:** the pool is global. A user may set their own radius, or say
   "open to moving" or "long distance is fine", as a preference or a dealbreaker. The companion
   asks where their life is heading, and the twin brings it up on the date.
4. **Overnight rehearsals.** For each user, the twin goes on simulated dates with a shortlist of
   candidates (§5). Candidates appear only as aliases ("Match A"). The user answers up to four
   checkpoints per date (§7).
5. **Candidate introduction.** Only on a mutual twin yes, no emergent dealbreaker, and no "No, not
   for me" from either human at the final checkpoint. The card says why: three quotes from the
   rehearsal, one thing to watch, one opener taken from the date.
6. **Photo gate, then humans decide.** Both humans see the other's photo and the date summary,
   still without a name, and each says yes or no (§8). Names, profile, the date transcript and
   chat unlock only on a mutual yes.
7. **Feedback closes the loop.** After a real date: "Was your twin right about you?" and "Would you
   see them again?" Answers recalibrate the twin and the scoring weights (§6).

## 4. Architecture
```
Mobile/web client ── API (FastAPI) ── Postgres (users, twins, traits, evidence, dates, verdicts)
                          │
                          ├── Accounts service (auth, sessions, consent, deletion; §8)
                          ├── Media service (pre-signed uploads, moderation, signed URLs) ── Object storage
                          ├── Verification adapter (liveness + face-match vendor; result only)
                          ├── Companion service (chat, trait extraction, dispute re-tests)
                          ├── Matching service (filters → handshake → candidate shortlist)
                          ├── Rehearsal workers (orchestrator + guardrails + scoring), queue-driven
                          └── LLM gateway (provider routing, rate limits, cost caps, record/replay)
```
- **Keep from the demo:** the orchestrator as a deterministic state machine, the two-channel turn
  format, guardrails in code, scoring in code, record/replay for testing and audits, call ids.
- **Add:** accounts, media and verification services (§8) and a photo-gate step after the twins'
  mutual yes. The twins never receive photos or face data; only the human-facing gate does.
- **Change:** SQLite → Postgres with row-level security; local disk → object storage; in-process tasks → a job queue (rehearsals are batch work, run
  overnight); single provider → an LLM gateway with per-role model routing (a small model for
  twin turns, a stronger one for votes and summaries); SSE stays for the live "watch your twin" view.
- **Twin memory:** today a twin is a persona prompt. In the full app it becomes a versioned record:
  traits with evidence, confidence, dispute history, and feedback from real dates. Every rehearsal
  stores which twin version ran it.

## 5. Matching at scale
Simulating every pair is impossible (N² dates × ~15 LLM calls). The funnel:

| Stage | Method | Cost |
|---|---|---|
| Hard filters | SQL: mutual orientation, age, goal; distance only if the user set one | ~0 |
| Handshake | Structured yes/no dealbreaker check (as in the demo) | ~0 |
| Shortlist | Twin-fit rules + embedding similarity of *behavioural* traits (not paper), plus exploration (research §3d: similarity predicts little, so keep some diversity) | cheap |
| Rehearsal | Full 18-turn, three-scene simulated date, top ~5 candidates per user per week | ~21 calls each |
| Introduction | Mutual twin yes, no human "no" at the last check-in, then a mutual yes at the photo gate; one intro at a time | — |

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

**Privacy before a match.** Nobody is named until a mutual yes at the photo gate (§8). Users see aliases ("Match A"),
opaque ids, an age band, and a generic dealbreaker reason. No name, job, city or exact age.
Partner names are masked in all text the browser receives.

**Transcript unlock.** The conversation is disclosed only after the mutual photo-gate yes, together with a
`reveal` event. A failed date shows a user only their own twin's side and the scores. The curtain
(internals view) stays a demo and developer tool. It is not a production feature.

**Audit log.** Every checkpoint question, answer, source (human or timeout), unlock and reveal is
logged with the twin version and call ids. Users can see who saw what and when.

## 8. Accounts, photos and verification (production)
This follows common practice among App Store dating apps, written briefly.

**Sign-up and login**
- Phone or email one-time codes, plus Sign in with Apple and Google. Apple requires an equivalent
  privacy-focused login option (such as Sign in with Apple) whenever a third-party login is offered.
- 18+ age gate at sign-up. Terms of service, plus separate explicit consent for biometric processing
  (the selfie check).
- In-app account deletion (an App Store requirement): removes profile, photos, twin, transcripts
  and rehearsals.
- Report and block on every profile and every intro card.

**Sessions and security**
- Mobile: short-lived access tokens plus rotating refresh tokens, kept in the platform keychain. Web:
  HttpOnly, SameSite cookies with a CSRF header.
- Rate limits on login, code requests and sign-up. Device attestation (App Attest on iOS, Play
  Integrity on Android) against bots and emulators.
- Secrets in a KMS. Encryption in transit and at rest. An audit log of sensitive actions.
  Least-privilege access for staff and services.

**Photos**
- The client uploads straight to object storage with a pre-signed URL. The server never proxies bytes.
- A worker re-encodes every image and strips EXIF and GPS data.
- Automated moderation (nudity, violence, apparent minors) runs before a photo is shown to anyone.
  Perceptual hashing checks against known-abuse hash lists.
- Photos are served through short-lived signed URLs. Buckets are never public.

**Selfie and liveness verification**
- A third-party "liveness + face-match" vendor category does the check. Which vendor any given app
  uses is not public, and this plan doesn't claim one.
- The selfie is compared with the profile photos. We store only the result, a timestamp and the
  vendor's reference id. No face templates are kept, and the selfie is deleted after the check.
- Re-verify when the profile photos change.
- Legal: face data used to identify a person is special-category data under GDPR Art. 9, so it needs
  explicit consent. Illinois BIPA requires written consent and a published retention schedule.

**Faces and the photo gate**
Looks matter. Physical attractiveness is the strongest predictor of initial desire (Walster et al.
1966; Eastwick & Finkel 2008). About half of a facial-attractiveness judgment is private taste
(Hönekopp 2006), so no model can predict it for a given person. Ratings also shift once people
know each other (Kniffin & Wilson 2004), so a face is not a final verdict either.

The AI never rates faces. Reasons: bias, biometric law, and trust (users would not accept "the
machine decided you are unattractive"). The twins' date is about personality and behaviour only.

The gate:
1. The twins vote mutual yes, no emergent dealbreaker, no human "No" at c4.
2. Both humans see the other's photo and the date summary, with no name.
3. Each answers yes or no. A timeout never counts as yes.
4. Only a mutual yes unlocks names, profile, transcript and chat.

Cost trade-off: each rehearsal is about 21 LLM calls, and the gate comes after it, so a rehearsal can
end in a photo "no". A photo pre-check before rehearsals would be cheaper, but it makes the product
appearance-first. We treat it as a future experiment, measured against the paper-vs-twin experiment
in §6.

**Data model sketch (Postgres, row-level security on every user-owned table)**

| Table | Holds |
|---|---|
| `users` | id, auth identities, birthdate, consent records, deletion state |
| `sessions`, `devices` | hashed refresh tokens, expiry, attestation status |
| `photos` | owner, storage key, moderation status, perceptual hash, order |
| `verifications` | user, result, timestamp, vendor reference. No images or templates |
| `personas`, `twin_versions` | profile, traits with evidence, dealbreakers, version history |
| `rehearsals` | pair, twin versions, call ids, events, verdict |
| `gate_decisions` | rehearsal, side, answer, source (`human` or `timeout`), timestamp |

**Demo vs production**

| Area | Hackathon demo | Production |
|---|---|---|
| Passwords and login | Email and password, scrypt hashing, 10-character minimum | Codes, Sign in with Apple/Google, rotating tokens |
| Sessions | HttpOnly SameSite=Lax cookie, only a token hash stored, 7-day expiry | Same idea, plus device attestation |
| CSRF and abuse | `X-Spark-CSRF` header, in-memory rate limits | Edge rate limits, bot defence |
| Age and consent | 18+ birthdate check, terms and photo-check consent | Same, with versioned consent records |
| Photos | Pillow re-encode to JPEG (EXIF stripped), owner-only access, size and count limits | Pre-signed uploads, moderation, hashing, signed URLs |
| Selfie check | Demo stub behind a provider interface. It is labelled in the UI, does no face matching, and keeps nothing | Liveness + face-match vendor, result only |
| Photo gate | Implemented: gate event, yes/no, timeout is no, reveal only on mutual yes | Same, asynchronous with push notifications |
| Account deletion | Implemented | Implemented, with an audit trail |
| Storage | SQLite and local disk | Postgres with RLS and object storage |
| Not built | Phone and email codes, social login, KMS, moderation, real liveness | All of these |

## 9. Trust, safety and privacy
- **Consent and transparency:** users see every trait, its quote, and why it was inferred.
- **Data:** chat transcripts encrypted at rest; delete account = delete transcripts, twin and
  rehearsals; no selling or training on user data without opt-in.
- **No proxying:** twins can't message humans, set up meetings or share contact details
  (`no_commitments` and `personal_info` guardrails, plus server-side checks on every intro).
- **Misrepresentation:** the twin is built from behaviour, so faking a paper profile doesn't help;
  selfie verification (§8) handles catfishing.
- **Safety at the human stage:** block/report, safe-date tips, no location sharing before both
  humans opt in.
- **Model risk:** guardrail violations logged and audited; a red-team set of adversarial personas
  (prompt injection in partner speech, attempts to extract the partner's profile) runs in CI.

## 10. Roadmap
| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Demo (now) | Replay demo, live mode, research-grounded engine | Hackathon submission |
| 1. Closed alpha (8 weeks) | 50–100 users, one language, a few overlapping time zones, any city; real onboarding; weekly rehearsals; manual intro review | Twin fidelity ≥ 70% "yes, that's me"; no guardrail leaks |
| 2. Beta (3 months) | Paper-vs-twin experiment; feedback loop; Postgres + queue; mobile web | Twin picks beat paper picks on mutual "see again" |
| 3. Launch (language by language) | Voice onboarding option; learned weights; freemium (e.g. 5 rehearsals/week free) | Retention and intro-acceptance targets met |

## 11. Risks
| Risk | Mitigation |
|---|---|
| Twin chemistry doesn't predict human chemistry | The experiment in §6 decides; fall back to twins as a conversation-practice and explanation tool |
| Users find "an AI dated for me" creepy | Frame as rehearsal, not proxy; humans answer checkpoints and meet only after a mutual yes; transcripts stay hidden until then; full transparency of the twin |
| LLM agreeableness flattens every date into "nice" | Persona stability rules, chameleon detection, friction events, behavioural probes in onboarding |
| Cost spikes | Batch overnight, small models for turns, cap rehearsals per user |
| Bias in the research base | Fairness checks per group; don't claim universality |
| Bias in the twins themselves | LLMs carry stereotypes about names, places and groups. Counterfactual audits (§12): rerun a sample of rehearsals with names and cities swapped and alert if votes or scores move |
| A global pool, but people meet in person | Distance and moving are user-owned preferences; life plans come up on the date; a video first meeting is offered before travel |

## 12. Values check: does the architecture serve the goal?
The goal is fewer, better first dates: introduce two people only after their twins got along on a
date, and only if both still want to meet once they see each other. Each value has to show up in
the architecture, or it is only a slogan.

| Value | Where it lives in the architecture | Status |
|---|---|---|
| Personality before photos | Matching service and twin prompts never receive photos or face data; the media service serves a photo only to the gate, and only after a mutual twin yes | Demo: done (photo gate, owner-only photos) |
| Humans judge faces, not the AI | No face-scoring model anywhere; the gate is a yes/no by each person | Demo: done |
| No geographic wall | Global candidate pool; the index is partitioned by language and time zone, not by city; distance is a field on the user's own preferences | Demo: global pool. Plan: fixed here (was a distance filter and a city-by-city launch) |
| Test the interaction | The rehearsal workflow is the core service; the funnel exists to choose who gets one | Demo: done (18 turns, check-ins, proof case) |
| Life plans surface on the date | The companion asks about the next few years; `Twin.life_plans` goes to the twin and the vote, never to the matcher | Demo: done |
| Humans stay in control | Four check-ins, a "no" that always wins, a timeout that never says yes, dispute-don't-edit | Demo: done |
| Nobody identified before a mutual yes | Aliases and masking on every event; reveal only after the gate | Demo: done |
| Fewer, deliberate intros | Rehearsals capped per user per week; success metric is a second date, not time in app | Plan |
| Fairness | Counterfactual audits (swap names/cities, rerun, compare votes); per-group outcome dashboards; twins get no demographic data beyond what the person says | Plan |

## 13. Scaling: capacity and cost
**Today (demo):** one FastAPI process with SQLite, live dates and rate limits in memory, so it can't
run as two copies. The real ceiling is the free LLM tier: about 100 calls a day per model, so
about 4 dates per model per day.

**Why it scales anyway:** the funnel caps rehearsals per user, so cost grows with users, not with
users squared; and rehearsals are batch work that runs overnight, so it can use batch pricing and
cheap off-peak capacity. A global pool also helps: a city never runs out of candidates.

**Back-of-envelope at 1 million users, up to 5 rehearsals each per week** (assumptions, to check
against real prices):
- 1M × 5 ÷ 2 people per date ≈ 2.5M rehearsals a week ≈ 360k a day ≈ 4 a second.
- × ~21 calls ≈ 90 LLM calls a second on average, a few hundred at peak.
- ~70k input and ~5k output tokens per rehearsal ≈ 25B input and 2B output tokens a day, most of
  the input a repeated persona prompt that caching makes cheap.
- At $0.10–0.40 per million tokens for small models: roughly $2–5k a day, about $1 per user per
  year; less with batch pricing or self-hosting. A frontier model on every turn costs ~10× more,
  which is why turns use a small model and only votes and summaries use a strong one.

| Stage | Users | What changes |
|---|---|---|
| Alpha | 100s | One app server, Postgres, Redis, object storage, a workflow engine for rehearsals, a paid LLM API |
| Beta | 10k–100k | Native apps with push check-ins, read replicas, autoscaling rehearsal workers, LLM gateway with batching |
| Growth | ~1M | Split services, an event bus, a candidate index partitioned by language/time zone, self-hosted small model |
| Large | 10M+ | Postgres sharded by user, multi-region, models fine-tuned on our own rehearsals |

The hard limits are not servers: enough people per language pool, LLM cost and rate limits, trust
and safety staffing, and the core bet in §6.
