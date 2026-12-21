/*
 * Spark Mirror frontend: one Alpine component drives the whole demo path
 * (landing → onboarding → twin card → matches → two dates + curtain → verdicts → final).
 *
 * Layout of this file:
 *   1. Constants (labels, pacing, colours)
 *   2. Event normalisation (one shape for every SSE event, whatever the wire format)
 *   3. API adapters: real HTTP/SSE, or fixtures (?fixture=1). Everything else is identical.
 *   4. EventPacer: buffers stream events and releases them at the chosen playback speed
 *   5. Chemistry chart (Chart.js)
 *   6. Avatars: cast portraits, generated ones, and the mystery avatar every match has before a reveal
 *   7. The Alpine component
 */
'use strict';

// ---------------------------------------------------------------- 1. constants

const FIXTURE_MODE = new URLSearchParams(window.location.search).get('fixture') === '1';
const TOTAL_TURNS = 18;
const MAX_RELAY_TEXT = 280;
/** Sent on every state-changing request; the server refuses account calls without it (CSRF defence). */
const CSRF_HEADER = 'X-Spark-CSRF';

/** A date has three scenes of six turns; each one adds a different kind of pressure. */
const SCENES = [
  { key: 'cafe', label: 'Café', short: 'café', icon: '☕', from: 1, to: 6 },
  { key: 'rain', label: 'Walk in the rain', short: 'rain walk', icon: '🌧', from: 7, to: 12 },
  { key: 'quiet', label: 'Somewhere quiet', short: 'quiet', icon: '📖', from: 13, to: 18 },
];

function sceneFor(turn) {
  return SCENES.find(scene => turn <= scene.to) ?? SCENES[SCENES.length - 1];
}

/** Both humans are asked at four checkpoints; the last one, after the goodbye, is asked directly. */
const TOTAL_CHECKPOINTS = 4;
const FINAL_CHECKPOINT = 4;
const CHECKPOINT_LABELS = { 1: 'The mix-up', 2: 'The rain', 3: 'The deeper moment', 4: 'After the goodbye' };

/** Speed multipliers. "skip" releases everything already buffered at once. */
const SPEEDS = { '1x': 1, '2x': 2, skip: Infinity };

const ONBOARDING_EVENTS = ['message', 'trait', 'dealbreaker', 'accuracy', 'done', 'error'];
const DATE_EVENTS = ['status', 'handshake', 'director', 'turn', 'guardrail', 'pause', 'resume',
  'checkpoint', 'learned', 'vote', 'photo_gate', 'photo_answer', 'verdict', 'reveal', 'error'];

const CLASH_LABELS = {
  MIRROR_TRAP: 'Mirror Trap',
  PACING_MISMATCH: 'Pacing Mismatch',
  EMERGENT_DEALBREAKER: 'Emergent Dealbreaker',
  CHAMELEON: 'Chameleon Detected',
  ANXIETY_SPIRAL: 'Anxiety Spiral',
  HIDDEN_VALUES: 'Hidden Values Clash',
};
const CLASH_EXPLAINERS = {
  MIRROR_TRAP: 'Both profiles said the same thing. Only one of them meant it.',
  PACING_MISMATCH: 'One twin sprints, the other strolls.',
  EMERGENT_DEALBREAKER: 'The profile passed the dealbreaker check. The behaviour did not.',
  CHAMELEON: 'Pleasant on the surface, but no real signal underneath.',
  ANXIETY_SPIRAL: 'Both waited to be reassured; nobody made the plan.',
  HIDDEN_VALUES: 'Every check passed. Then they talked about the next few years.',
};
const GUARDRAIL_LABELS = {
  personal_info: 'personal info',
  no_commitments: 'real-world commitment',
  dealbreaker: 'dealbreaker',
};
const DIRECTOR_ICONS = { cafe_mixup: '☕', rainstorm: '🌧', quiet_moment: '📖', scene_change: '🎬' };
// Only the pressure events get a marker on the chart; scene changes are already the shaded bands.
const CHART_MARKED_EVENTS = new Set(['cafe_mixup', 'rainstorm', 'quiet_moment']);
const PICK_LABELS = { paper: "Paper's pick", twin: "Twin's pick" };

// Signal tags coloured by what they mean for the date. These sets only *colour* the tags we
// know; the backend may add new ones at any time, and those render as a neutral grey chip with
// a humanised name (see tagTone / tagLabel), never as an error.
// MIRRORING is deliberately neither good nor bad: it *feels* positive in the moment but is the
// Chameleon signal, so it gets its own amber "mirror" tone.
// Current research-grounded tags first; the older names (CURIOUS_QUESTION, REASSURED,
// PLAN_OFFERED, ANXIETY_SPIKE) stay so existing fixtures and recordings keep their colours.
const POSITIVE_TAGS = new Set(['FELT_UNDERSTOOD', 'FOLLOW_UP_QUESTION', 'DISCLOSED', 'CELEBRATED',
  'SHARED_LAUGH', 'REPAIR_ATTEMPT', 'VALUES_ALIGN',
  'CURIOUS_QUESTION', 'REASSURED', 'PLAN_OFFERED']);
const NEGATIVE_TAGS = new Set(['DISMISSED', 'VALUES_CLASH', 'BOUNDARY_HIT', 'PACING_CLASH', 'RUDE_TO_STAFF',
  'ANXIETY_SPIKE']);
const MIRROR_TAGS = new Set(['MIRRORING']);

// Optional verdict.components (each 0..100): the parts the chemistry score is built from.
// Unknown component names still render, humanised, so the backend can add parts freely.
const COMPONENT_LABELS = {
  signals: 'Signals on the date',
  responsiveness: 'Felt understood',   // responsiveness; full word would truncate in the panel
  reciprocity: "Matched each other's openness",
  repair: 'Repaired the mix-up',
  style: 'Style match',
  humans: "Both humans' check-ins",
};

// One colour per date lane, used for the lane dot, the curtain header and its chart line so
// identity matches everywhere. Blue for the paper's pick, the brand pink for the twin's pick:
// a pair that stays distinguishable for the common colour-vision deficiencies.
const LANE_COLORS = ['#338ced', '#f0609e'];

// Base delays in ms at 1× speed. Replay streams arrive almost instantly; these give them a
// human rhythm so a judge can actually read along.
const DATE_EVENT_DELAYS = {
  status: 0, handshake: 900, director: 1300, guardrail: 900, pause: 600, resume: 500,
  checkpoint: 400, learned: 400, vote: 900, photo_gate: 800, photo_answer: 900, verdict: 1200, reveal: 900, error: 0,
};
const ONBOARDING_EVENT_DELAYS = { trait: 550, dealbreaker: 450, accuracy: 150, done: 300, error: 0 };

function dateEventDelay(event) {
  if (event.type === 'turn') return 1100 + Math.min(textLength(event.payload.speech) * 9, 1400);
  return DATE_EVENT_DELAYS[event.type] ?? 600;
}

/** Companion messages wait as if being typed; the human's lines appear a bit faster. */
function onboardingEventDelay(event) {
  if (event.type !== 'message') return ONBOARDING_EVENT_DELAYS[event.type] ?? 300;
  const { role, text } = normalizeChatMessage(event.payload);
  return role === 'companion'
    ? 350 + Math.min(textLength(text) * 8, 1100)
    : 300 + Math.min(textLength(text) * 5, 700);
}

function textLength(text) {
  return typeof text === 'string' ? text.length : 0;
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

// ---- accounts: what the forms offer (the server validates again; these only shape the form)

const GENDERS = [
  { value: 'man', label: 'Man', plural: 'Men' },
  { value: 'woman', label: 'Woman', plural: 'Women' },
  { value: 'non-binary', label: 'Non-binary', plural: 'Non-binary people' },
];
/** Four yes/no facts; each can also be a dealbreaker. `rejects` is what the dealbreaker says in plain words. */
const FACT_QUESTIONS = [
  { key: 'smokes', ask: 'I smoke', rejects: 'Someone who smokes', label: 'Smoking' },
  { key: 'drinks_heavily', ask: 'I drink heavily', rejects: 'Someone who drinks heavily', label: 'Heavy drinking' },
  { key: 'rude_to_staff', ask: "I'm sometimes rude to waiters, drivers, staff", rejects: 'Someone who is rude to service staff', label: 'Rudeness to service staff' },
  { key: 'wants_long_term', ask: "I'm looking for something long-term", rejects: 'Someone who does not want anything long-term', label: 'Not wanting anything long-term' },
];
/** What someone is looking for. Neutral wording on purpose: none of these is the "right" answer. */
const RELATIONSHIP_GOALS = [
  { value: 'long_term', label: 'Something long-term' },
  { value: 'short_term', label: 'Something short-term' },
  { value: 'open', label: 'Open to either' },
];
/** The yes/no list in the profile form: long-term is now answered by the goal above it. */
const FORM_FACT_QUESTIONS = FACT_QUESTIONS.filter(q => q.key !== 'wants_long_term');
const PROFILE_CHIP_GROUPS = [
  { field: 'self_traits', title: 'How I would describe myself', hint: 'e.g. curious, easygoing' },
  { field: 'values', title: 'What matters to me', hint: 'e.g. honesty, family' },
  { field: 'interests', title: 'Into lately', hint: 'e.g. climbing, sourdough' },
];
const MAX_PHOTOS = 6;
const MAX_CHIPS = 8;
const MAX_CHIP_CHARS = 40;
/** The companion's first line (the server opens every conversation with the same words). */
const COMPANION_OPENING = "Hey! I'm your companion, basically the friend who asks too many questions so your twin doesn't have to. "
  + 'Heads-up: some things I ask may shape how your twin acts on dates. '
  + "Me first: I've been weirdly into sourdough videos this week. What's something you've been into lately that you could talk about forever?";
const SIGNED_IN_HINT = 'sparkMirrorSignedIn';   // so a visitor who never signed in doesn't probe /api/me and log a 401

function emptyProfileForm() {
  return {
    gender: '', interested_in: [], relationship_goal: '', city: '', job: '', headline: '',
    self_traits: [], values: [], interests: [],
    facts: { smokes: null, drinks_heavily: null, rude_to_staff: null, wants_long_term: null },
    dealbreakers: [],
  };
}

/** Rough password hint: the server enforces the real rule (10+ characters, not a common one). */
function passwordStrength(password) {
  const length = [...password].length;
  if (length === 0) return { level: 0, text: 'At least 10 characters. A few random words work well.' };
  if (length < 10) return { level: 1, text: `${10 - length} more character${10 - length === 1 ? '' : 's'} to go.` };
  if (new Set(password.toLowerCase()).size < 4) return { level: 1, text: 'Too repetitive. Try a longer phrase.' };
  return length >= 14 ? { level: 3, text: 'Strong.' } : { level: 2, text: 'Good. Longer is stronger.' };
}

// ---------------------------------------------------------------- 2. event normalisation

/**
 * Turn any incoming event into `{type, date_id, payload}`.
 * Accepts the three shapes a server might reasonably send:
 *   - `{type, date_id?, payload}`           (DateEvent, or an onboarding event wrapped the same way)
 *   - `{type, ...fields}`                   (flat object with a type field)
 *   - `{...fields}` on a named SSE event    (the SSE event name is the type)
 */
function normalizeEvent(eventName, data) {
  if (data && typeof data.type === 'string') {
    const payload = 'payload' in data ? data.payload : data;
    return { type: data.type, date_id: data.date_id ?? null, payload: payload ?? {} };
  }
  return { type: eventName, date_id: null, payload: data ?? {} };
}

function parseEventData(raw) {
  try {
    return JSON.parse(raw);
  } catch {
    return { type: 'error', payload: { message: 'The server sent an event we could not read.' } };
  }
}

/** Onboarding message payloads: tolerate `from|role|speaker` and `text|content`, map LLM role names. */
function normalizeChatMessage(payload) {
  const role = payload.from ?? payload.role ?? payload.speaker ?? 'companion';
  const isHuman = ['human', 'user'].includes(role);
  return {
    role: isHuman ? 'human' : 'companion',
    text: payload.text ?? payload.content ?? '',
    // Optional research annotations (shown only with the curtain lifted): why the companion
    // asked, and what it noticed. Absent in older replays → null → nothing renders.
    question: payload.question ?? null,   // arc key, e.g. "broken_plan"
    reveals: payload.reveals ?? null,     // what the answer reveals about the person
    basis: payload.basis ?? null,         // research citation, e.g. "Taylor & Small 2002"
    probe: payload.probe ?? null,         // a live test (e.g. good news, a disagreement), not just a question
    noticed: payload.noticed ?? null,     // on a human reply to a probe: what the companion saw
  };
}

/** Accuracy may arrive as 0..1 or 0..100, bare or as `{value}` / `{accuracy}`. Always return 0..100. */
function normalizeAccuracy(payload) {
  const raw = typeof payload === 'number' ? payload : (payload.value ?? payload.accuracy ?? 0);
  const percent = raw <= 1 ? raw * 100 : raw;
  return Math.max(0, Math.min(100, Math.round(percent)));
}

// ---------------------------------------------------------------- 3. API adapters

/** Every adapter offers the same three calls, so the component never knows which one it has. */
function createApi() {
  return FIXTURE_MODE ? createFixtureApi() : createHttpApi();
}

async function readJsonResponse(response, path) {
  if (response.ok) return response.json();
  let detail = '';
  try {
    detail = (await response.json()).detail ?? '';
  } catch {
    // Body was not JSON; the status code alone will have to do.
  }
  throw new Error(`Request to ${path} failed (${response.status})${detail ? `: ${detail}` : ''}`);
}

async function fetchJson(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Can't reach the Spark Mirror server. Is it running?");
  }
  return readJsonResponse(response, path);
}

function createHttpApi() {
  return {
    getJson: path => fetchJson(path),

    postJson: (path, body) => fetchJson(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', [CSRF_HEADER]: '1' },
      credentials: 'same-origin',
      body: JSON.stringify(body),
    }),

    /**
     * Open an SSE stream. `onEvent` gets normalised events; `onConnectionLost` fires once if the
     * connection drops. We close on any connection error because EventSource would otherwise
     * reconnect and replay the whole stream from the start, duplicating every event.
     */
    openStream(path, eventNames, onEvent, onConnectionLost) {
      const source = new EventSource(path);
      const listen = name => message => {
        const isConnectionError = name === 'error' && !message.data;
        if (isConnectionError) {
          source.close();
          onConnectionLost();
          return;
        }
        onEvent(normalizeEvent(name, parseEventData(message.data)));
      };
      // "message" also catches events the server sends without an `event:` name.
      for (const name of new Set(['message', ...eventNames])) source.addEventListener(name, listen(name));
      return { close: () => source.close() };
    },
  };
}

// ---- account requests (forms need the server's own words, so they don't use fetchJson)

class AccountError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

const FIELD_LABELS = {
  email: 'Email', password: 'Password', name: 'Name', birthdate: 'Birthdate', gender: 'Gender',
  interested_in: 'Interested in', city: 'City', job: 'Job', headline: 'Headline',
  self_traits: 'Traits', values: 'Values', interests: 'Interests', facts: 'Facts', dealbreakers: 'Dealbreakers',
};
const STATUS_FALLBACKS = {
  400: 'That did not go through. Check the form and try again.',
  401: 'Please sign in.',
  403: 'The server refused that request.',
  409: 'That conflicts with what is already saved.',
  413: 'That file is too large (5 MB at most).',
  415: 'That file type is not supported. Use a JPEG, PNG or WebP photo.',
  422: 'Some of that is not valid. Check the form and try again.',
  429: 'Too many attempts. Try again in a few minutes.',
};

/** FastAPI sends `detail` as a string (our own errors) or a list (validation); both become one sentence. */
function detailText(detail, status) {
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map(item => {
      const field = FIELD_LABELS[[...(item.loc ?? [])].reverse().find(part => FIELD_LABELS[part])] ?? '';
      const message = String(item.msg ?? 'is not valid').replace(/^Value error, /, '');
      return field ? `${field}: ${message}` : message;
    }).join(' ');
  }
  return STATUS_FALLBACKS[status] ?? `Something went wrong (${status}).`;
}

/** JSON or FormData in, parsed JSON (or null for a 204) out. Throws AccountError with a readable message. */
async function accountRequest(method, path, body) {
  if (FIXTURE_MODE) throw new AccountError(0, 'Accounts need the real server. Open the page without ?fixture=1.');
  const headers = { [CSRF_HEADER]: '1' };
  const options = { method, headers, credentials: 'same-origin' };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new AccountError(0, "Can't reach the Spark Mirror server. Is it running?");
  }
  if (response.status === 204) return null;
  let data = null;
  try {
    data = await response.json();
  } catch {
    // An empty or non-JSON body: the status code alone decides the message.
  }
  if (!response.ok) throw new AccountError(response.status, detailText(data?.detail, response.status));
  return data;
}

// Which fixture file answers which API path (only Maya has persona-specific fixtures).
const FIXTURE_ROUTES = [
  [/^\/api\/health$/, () => 'health.json'],
  [/^\/api\/demo-humans$/, () => 'demo-humans.json'],
  [/^\/api\/onboarding\/([\w-]+)\/stream$/, id => `onboarding-${id}.json`],
  [/^\/api\/twin\/([\w-]+)$/, id => `twin-${id}.json`],
  [/^\/api\/matches\/([\w-]+)$/, id => `matches-${id}.json`],
  [/^\/api\/dates\/stream/, () => 'dates-stream.json'],
  [/^\/api\/dates\/for\/([\w-]+)$/, id => `dates-${id}.json`],   // fixture-only key, see postJson
];

// How fast the fake server "sends". Real replay also sends fast; the EventPacer does the pacing.
const FIXTURE_SEND_GAP_MS = 25;

/**
 * Fixture mode: a tiny fake backend that reads static/fixtures/*.json. It also mimics the one
 * piece of server behaviour the UI depends on: after a `pause`, that date's events stop until
 * the relay answer is posted (the UI posts `{timeout: true}` itself when its countdown ends),
 * then a `resume` event is sent.
 */
function createFixtureApi() {
  const relayWaiters = new Map(); // date_id → function(relayBody) that resumes that date

  async function loadFixture(path) {
    const route = FIXTURE_ROUTES.find(([pattern]) => pattern.test(path));
    if (!route) throw new Error(`Fixture mode has no data for ${path}.`);
    const [pattern, fileFor] = route;
    const file = fileFor(...path.match(pattern).slice(1));
    const response = await fetch(`fixtures/${file}`);
    if (!response.ok) throw new Error(`Fixture mode has no recorded data for this step (missing fixtures/${file}). Try Maya.`);
    return response.json();
  }

  function waitForRelay(dateId) {
    return new Promise(resolve => {
      relayWaiters.set(dateId, ({ answer, timeout }) => {
        relayWaiters.delete(dateId);
        resolve(timeout
          ? { answer: 'No answer, so the twin used the stored persona.', source: 'timeout' }
          : { answer, source: 'human' });
      });
    });
  }

  /**
   * Play one date's events in order, holding at each pause like the real orchestrator does.
   * The recording holds one answer per checkpoint; the judge's real answer replaces "your" side,
   * and a "No, not for me" at the final checkpoint withholds the intro, as the server would.
   */
  async function playDate(events, emit) {
    let lastAnswer = null;      // {answer, chip, source, valence} from the latest checkpoint pause
    let lastAsk = null;         // the human's answer to the latest twin ask
    let humanSaidNo = false;
    let gateNo = null;          // set once the photo gate is answered "no" (or times out)
    for (const recorded of events) {
      await sleep(FIXTURE_SEND_GAP_MS);
      let event = recorded;
      if (event.type === 'checkpoint' && lastAnswer) event = withMyAnswer(event, lastAnswer);
      if (event.type === 'learned' && lastAsk) event = { ...event, payload: { ...event.payload, answer: lastAsk.answer } };
      if (event.type === 'photo_answer') event = withMyGateAnswer(event, gateNo);
      if (event.type === 'verdict' && (humanSaidNo || gateNo)) {
        const summary = gateNo ? `${event.payload.summary} ${gateNo.sentence}` : event.payload.summary;
        event = { ...event, payload: { ...event.payload, intro_unlocked: false, summary } };
      }
      if (event.type === 'reveal' && (humanSaidNo || gateNo)) continue;
      emit(event);
      if (event.type === 'photo_gate') {
        const { answer, source } = await waitForRelay(event.date_id);
        const said = source === 'human' && answer === event.payload.chips?.[0];
        gateNo = said ? null : {
          source, sentence: source === 'human'
            ? 'You passed after seeing their photo, so nothing was shared.'
            : "You didn't answer the photo check, so nothing was shared.",
        };
        continue;
      }
      if (event.type !== 'pause') continue;
      const { answer, source } = await waitForRelay(event.date_id);
      const chips = event.payload.chips ?? [];
      const chip = chips.includes(answer) ? answer : null; // which recorded branch
      const { checkpoint, turn, kind = 'checkpoint' } = event.payload;
      if (kind === 'twin_ask') {
        // A twin ask has no scored checkpoint: it only changes what the twin knows.
        lastAsk = { answer, source };
        emit({ type: 'resume', date_id: event.date_id, payload: { kind, turn, answer, source, chip } });
        continue;
      }
      lastAnswer = { answer, chip, source, valence: fixtureValence(checkpoint, chips, chip) };
      if (checkpoint === FINAL_CHECKPOINT && chip === chips[chips.length - 1]) humanSaidNo = true;
      emit({ type: 'resume', date_id: event.date_id, payload: { kind, turn, checkpoint, answer, source, chip } });
    }
  }

  /** The recording says yes on both sides; the judge's real answer replaces side a. */
  function withMyGateAnswer(event, gateNo) {
    const answers = (event.payload.answers ?? []).map(a => (a.side !== 'a' || !gateNo ? a : {
      ...a, chip: 1, answer: 'Not for me', source: gateNo.source === 'human' ? 'human' : 'timeout',
    }));
    return { ...event, payload: { ...event.payload, answers, met: answers.every(a => a.chip === 0) } };
  }

  function withMyAnswer(event, mine) {
    const answers = (event.payload.answers ?? []).map(a => (a.side === 'a' ? { ...a, ...mine } : a));
    return { ...event, payload: { ...event.payload, answers } };
  }

  /** The final checkpoint's chips run yes → maybe → no; earlier ones carry no sign of their own. */
  function fixtureValence(checkpoint, chips, chip) {
    if (checkpoint !== FINAL_CHECKPOINT || !chip) return 0;
    return [1, 0, -1][chips.indexOf(chip)] ?? 0;
  }

  /** Dates run concurrently: split the recorded stream per date and play each independently. */
  function playDates(events, emit) {
    const byDate = new Map();
    for (const event of events) {
      if (!byDate.has(event.date_id)) byDate.set(event.date_id, []);
      byDate.get(event.date_id).push(event);
    }
    return Promise.all([...byDate.values()].map(dateEvents => playDate(dateEvents, emit)));
  }

  async function playSequence(events, emit) {
    for (const event of events) {
      await sleep(FIXTURE_SEND_GAP_MS);
      emit(event);
    }
  }

  return {
    getJson: loadFixture,

    async postJson(path, body) {
      const relay = path.match(/^\/api\/relay\/([\w-]+)\/answer$/);
      if (relay) {
        relayWaiters.get(relay[1])?.(body);
        return { ok: true };
      }
      if (/^\/api\/twin\/[\w-]+\/dispute$/.test(path)) return { trait: { name: body.trait, status: 'disputed' } };
      // Recorded dates exist per demo human, so key the fixture by the persona in the body.
      if (path === '/api/dates') return loadFixture(`/api/dates/for/${body.persona_id}`);
      return loadFixture(path);
    },

    openStream(path, _eventNames, onEvent) {
      let closed = false;
      const emit = event => {
        if (!closed) onEvent(normalizeEvent(event.type, event));
      };
      const play = path.startsWith('/api/dates/stream') ? playDates : playSequence;
      loadFixture(path)
        .then(events => play(events, emit))
        .catch(error => emit({ type: 'error', payload: { message: error.message } }));
      return { close: () => { closed = true; } };
    },
  };
}

// ---------------------------------------------------------------- 4. pacing

/**
 * Buffers events and releases them one at a time with a per-event delay divided by the
 * current speed. One pacer per stream lane, so a paused date never holds up the other one.
 */
class EventPacer {
  /**
   * @param {(event) => void} deliver      called when an event is released
   * @param {(event) => number} delayFor   base delay (ms at 1×) before an event is released
   * @param {() => number} getSpeed        current multiplier (Infinity = release immediately)
   * @param {(next) => void} [onWaiting]   told which event is waiting (or null), e.g. for "typing…"
   */
  constructor(deliver, delayFor, getSpeed, onWaiting = () => {}) {
    this.deliver = deliver;
    this.delayFor = delayFor;
    this.getSpeed = getSpeed;
    this.onWaiting = onWaiting;
    this.queue = [];
    this.timer = null;
  }

  push(event) {
    this.queue.push(event);
    if (this.timer === null) this.scheduleNext();
  }

  scheduleNext() {
    const next = this.queue[0] ?? null;
    this.onWaiting(next);
    if (!next) return;
    const speed = this.getSpeed();
    const delay = speed === Infinity ? 0 : this.delayFor(next) / speed;
    this.timer = setTimeout(() => this.releaseNext(), delay);
  }

  releaseNext() {
    this.timer = null;
    const event = this.queue.shift();
    try {
      this.deliver(event);
    } catch (error) {
      // One bad event must not freeze the whole lane.
      console.error('Failed to show event', event, error);
    }
    this.scheduleNext();
  }

  /** Speed changed: re-time the waiting event instead of letting it sit out the old delay. */
  retime() {
    if (this.timer === null) return;
    clearTimeout(this.timer);
    this.timer = null;
    this.scheduleNext();
  }

  stop() {
    clearTimeout(this.timer);
    this.timer = null;
    this.queue = [];
  }
}

// ---------------------------------------------------------------- 5. chemistry chart

/*
 * Two lines, one per date, on one 0..100 axis. Kept outside Alpine: Chart.js objects must not be proxied.
 *
 * The x axis is turns 1..18 plus a last "Final" slot, shaded by scene (café / rain walk / quiet),
 * with an icon above each turn where the director made something happen. Per-turn points are the running chemistry from
 * signals alone; the verdict's chemistry_score is a composite (signals + responsiveness,
 * reciprocity, repair, style), so it can jump away from the last turn. The Final point is drawn
 * with a dashed segment and a diamond marker, and the "Why this score" panel next to the chart
 * explains the jump.
 */
const FINAL_LABEL = 'Final';

function finalIndex(chart) {
  return chart.data.labels.length - 1;
}

const SCENE_BAND_FILLS = ['rgba(251, 191, 36, 0.07)', 'rgba(56, 189, 248, 0.08)', 'rgba(167, 139, 250, 0.09)'];

/**
 * Draws the scene bands (behind the lines) and the director icons (above the plot). Markers live
 * on the chart instance as `chart.$directorMarkers` (turn → icon), set by markDirectorTurn.
 */
const sceneBandsPlugin = {
  id: 'sceneBands',
  beforeDatasetsDraw(chart) {
    const { ctx, chartArea: area, scales: { x } } = chart;
    if (!area || !x) return;
    const step = x.getPixelForValue(1) - x.getPixelForValue(0);
    ctx.save();
    SCENES.forEach((scene, i) => {
      const left = Math.max(area.left, x.getPixelForValue(scene.from - 1) - step / 2);
      const right = Math.min(area.right, x.getPixelForValue(scene.to - 1) + step / 2);
      ctx.fillStyle = SCENE_BAND_FILLS[i % SCENE_BAND_FILLS.length];
      ctx.fillRect(left, area.top, right - left, area.bottom - area.top);
      ctx.fillStyle = 'rgba(203, 213, 225, 0.55)';
      ctx.font = '10px "JetBrains Mono", monospace';
      ctx.textBaseline = 'top';
      ctx.fillText(scene.short, left + 4, area.top + 3);
    });
    ctx.restore();
  },
  afterDatasetsDraw(chart) {
    const { ctx, chartArea: area, scales: { x } } = chart;
    const markers = chart.$directorMarkers;
    if (!area || !x || !markers?.size) return;
    ctx.save();
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'bottom';
    for (const [turn, icon] of markers) {
      const px = x.getPixelForValue(turn - 1);
      ctx.strokeStyle = 'rgba(251, 191, 36, 0.35)';
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(px, area.top + 14);
      ctx.lineTo(px, area.bottom);
      ctx.stroke();
      ctx.fillText(icon, px, area.top + 30);
    }
    ctx.restore();
  },
};

function createChemistryChart(canvas, lanes) {
  const labels = [...Array.from({ length: TOTAL_TURNS }, (_, i) => String(i + 1)), FINAL_LABEL];
  const isFinal = ctx => ctx.dataIndex === finalIndex(ctx.chart);
  const chart = new Chart(canvas, {
    type: 'line',
    plugins: [sceneBandsPlugin],
    data: {
      labels,
      datasets: lanes.map(lane => ({
        label: `${lane.partner.name} · ${PICK_LABELS[lane.pick] ?? 'date'}`,
        data: Array(labels.length).fill(null),
        borderColor: lane.color,
        backgroundColor: lane.color,
        borderWidth: 2,
        pointStyle: ctx => (isFinal(ctx) ? 'rectRot' : 'circle'),
        pointRadius: ctx => (isFinal(ctx) ? 7 : 4),
        pointHoverRadius: 8,
        pointBorderColor: '#0d1117',
        pointBorderWidth: 2,
        tension: 0.3,
        spanGaps: true,
        // The step into the Final point is a different kind of number, so it is dashed.
        segment: { borderDash: ctx => (ctx.p1DataIndex === finalIndex(ctx.chart) ? [5, 4] : undefined) },
      })),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 350 },
      interaction: { mode: 'index', intersect: false },
      scales: {
        y: {
          min: 0, max: 100,
          ticks: { stepSize: 25, color: '#9c9c9c', font: { family: 'JetBrains Mono', size: 11 } },
          grid: { color: 'rgba(255,255,255,0.06)' },
          border: { display: false },
        },
        x: {
          ticks: {
            maxRotation: 0,
            autoSkipPadding: 4,
            font: ctx => ({ family: 'JetBrains Mono', size: 11, weight: ctx.index === finalIndex(ctx.chart) ? '600' : '400' }),
            color: ctx => (ctx.index === finalIndex(ctx.chart) ? '#f5f5f5' : '#9c9c9c'),
          },
          grid: { display: false },
        },
      },
      plugins: {
        legend: {
          position: 'top', align: 'end',
          labels: { color: '#e5e7eb', usePointStyle: true, pointStyle: 'circle', boxWidth: 8, font: { family: 'JetBrains Mono', size: 11 } },
        },
        tooltip: {
          callbacks: {
            title: items => {
              const index = items[0]?.dataIndex ?? 0;
              if (index === finalIndex(items[0].chart)) return 'Final';
              return `Turn ${index + 1} · ${sceneFor(index + 1).label}`;
            },
            label: ctx => (ctx.dataIndex === finalIndex(ctx.chart)
              ? ` ${ctx.dataset.label}: ${ctx.parsed.y}% final chemistry (composite)`
              : ` ${ctx.dataset.label}: ${ctx.parsed.y}% chemistry`),
          },
        },
      },
    },
  });
  chart.$directorMarkers = new Map();
  return chart;
}

/** Retitle a lane's line, e.g. once a mutual yes reveals who "Match C" was. */
function renameChartLane(chart, laneIndex, label) {
  if (!chart?.data.datasets[laneIndex]) return;
  chart.data.datasets[laneIndex].label = label;
  chart.update('none');
}

function plotChemistry(chart, laneIndex, turn, chemistry) {
  if (!chart || turn < 1) return;
  // A longer date than expected: add turn slots *before* the Final slot, keeping data aligned.
  while (finalIndex(chart) < turn) {
    const at = finalIndex(chart);
    chart.data.labels.splice(at, 0, String(at + 1));
    for (const dataset of chart.data.datasets) dataset.data.splice(at, 0, null);
  }
  chart.data.datasets[laneIndex].data[turn - 1] = chemistry;
  chart.update();
}

/** The verdict's composite score, plotted in the Final slot for that lane. */
function plotFinalChemistry(chart, laneIndex, chemistry) {
  if (!chart || chemistry == null) return;
  chart.data.datasets[laneIndex].data[finalIndex(chart)] = chemistry;
  chart.update();
}

/** Mark a director event above its turn (☕ / 🌧 / 📖) so dips in the lines have a visible cause. */
function markDirectorTurn(chart, turn, kind) {
  if (!chart || turn < 1 || !CHART_MARKED_EVENTS.has(kind)) return;
  chart.$directorMarkers.set(turn, DIRECTOR_ICONS[kind]);
  chart.update('none');
}

// ---------------------------------------------------------------- 6. illustrated avatars

/*
 * Dating apps are photo-first, but this demo has no real people, and stock faces would imply
 * real ones. Instead every person gets a small illustrated portrait, built locally from their
 * id: same id → same picture on every screen (landing card, twin card, matches, date lanes),
 * so the judge recognises "Pranav" at a glance. Nothing is fetched from anywhere.
 *
 * Features are chosen by hashing the id, never from gender or name: the drawing is decoration,
 * not a claim about who someone is.
 */

// Soft two-stop backgrounds in the app's blush family, plus a couple of cooler ones for variety.
const AVATAR_BACKDROPS = [
  ['#ffd6e4', '#ffb3cb'], ['#ffe3d3', '#ffc2a8'], ['#f3dcff', '#e0b8ff'], ['#d9ecff', '#b8d8ff'],
  ['#ffe9b8', '#ffd27a'], ['#d6f5e8', '#aee8d0'], ['#ffd9d0', '#ffb0b8'],
];
const AVATAR_SKIN = ['#f9d7c0', '#f1c19f', '#dfa57c', '#c68660', '#a4694a', '#7c4a32'];
const AVATAR_HAIR = ['#2b1d16', '#4a2c1d', '#7a4a2a', '#b07a45', '#1f1f2b', '#8a3b3b', '#d9b26f'];
const AVATAR_TOPS = ['#ec4899', '#f472b6', '#fb7185', '#a78bfa', '#38bdf8', '#34d399', '#f59e0b', '#ffffff'];

/** A circle as a path sub-shape, so a hairstyle stays a single `d` string. */
function circlePath(cx, cy, r) {
  return `M${cx - r} ${cy} a${r} ${r} 0 1 0 ${2 * r} 0 a${r} ${r} 0 1 0 ${-2 * r} 0 Z`;
}

// Hair styles as [shape drawn behind the head, shape drawn over the head]. Head: ellipse at 50,46.
const AVATAR_HAIRSTYLES = [
  // long, past the shoulders
  ['M32 47 C29 24 71 24 68 47 L71 78 C62 83 38 83 29 78 Z', 'M34 44 C35 27 65 27 66 44 C59 36 44 35 34 44 Z'],
  // short crop
  ['', 'M34 45 C32 26 68 26 66 45 C63 37 57 33 50 34 C43 33 37 37 34 45 Z'],
  // top bun
  ['', `M35 43 C35 28 65 28 65 43 C58 36 42 36 35 43 Z ${circlePath(50, 24, 8)}`],
  // curls: a ring of small circles around the crown
  [[[34, 46, 7], [35, 36, 7], [41, 29, 7], [50, 26, 7], [59, 29, 7], [65, 36, 7], [66, 46, 7]]
    .map(([x, y, r]) => circlePath(x, y, r)).join(' '),
  'M35 41 C38 32 62 32 65 41 C58 37 42 37 35 41 Z'],
  // side part, chin length
  ['M33 46 C31 26 69 26 67 46 L67 62 C62 64 60 60 60 56 L40 56 C40 60 38 64 33 62 Z',
    'M34 45 C33 28 66 26 66 42 C56 40 46 36 40 31 C38 36 36 41 34 45 Z'],
  // close shave
  ['', 'M35 42 C35 30 65 30 65 42 C60 38 40 38 35 42 Z'],
];

/** FNV-1a: tiny, stable string hash. Each feature reads a different slice of the bits. */
function hashString(text) {
  let hash = 0x811c9dc5;
  for (const char of String(text)) {
    hash ^= char.codePointAt(0);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash;
}

/**
 * Each feature hashes the seed with its own label, so features vary independently: two people
 * who happen to share a backdrop still differ in hair, skin, top and so on.
 */
function pickFor(seed, feature, list) {
  return list[hashString(`${seed}#${feature}${AVATAR_SALT}`) % list.length];
}

// Any salt gives stable avatars; this one was chosen by a small search so that the people who
// meet in the demo (Maya/Leo/Pranav, Dev/Zara/Noor) never share a backdrop, skin tone or hairstyle.
// With no salt, Maya and Pranav came out near-identical, which made "You × Pranav" read as one face.
const AVATAR_SALT = '198';

// The whole portrait (for big profile photos) or a crop around the face (for small round chips,
// where the full figure would shrink to a dot).
const AVATAR_VIEWBOXES = { portrait: '0 0 100 100', face: '20 15 60 60' };

function avatarSvg(rawSeed, crop = 'portrait') {
  const seed = rawSeed || 'someone';
  const [bgFrom, bgTo] = pickFor(seed, 'backdrop', AVATAR_BACKDROPS);
  const skin = pickFor(seed, 'skin', AVATAR_SKIN);
  const hair = pickFor(seed, 'hair', AVATAR_HAIR);
  const top = pickFor(seed, 'top', AVATAR_TOPS);
  const [hairBack, hairFront] = pickFor(seed, 'style', AVATAR_HAIRSTYLES);
  const glasses = hashString(`${seed}#glasses${AVATAR_SALT}`) % 4 === 0;
  const id = `g${hashString(seed).toString(36)}`; // gradient ids must be unique per document
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${AVATAR_VIEWBOXES[crop] ?? AVATAR_VIEWBOXES.portrait}">
<defs><linearGradient id="${id}" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="${bgFrom}"/><stop offset="1" stop-color="${bgTo}"/></linearGradient></defs>
<rect width="100" height="100" fill="url(#${id})"/>
<circle cx="82" cy="18" r="22" fill="#ffffff" opacity="0.28"/>
<circle cx="14" cy="88" r="16" fill="#ffffff" opacity="0.2"/>
${hairBack ? `<path d="${hairBack}" fill="${hair}"/>` : ''}
<path d="M16 100 C16 82 31 73 50 73 C69 73 84 82 84 100 Z" fill="${top}"/>
<path d="M43 60 L57 60 L57 75 C53 78 47 78 43 75 Z" fill="${skin}"/>
<path d="M43 68 C47 71 53 71 57 68 L57 62 L43 62 Z" fill="#000" opacity="0.08"/>
<ellipse cx="50" cy="46" rx="15.5" ry="17.5" fill="${skin}"/>
<path d="${hairFront}" fill="${hair}"/>
<circle cx="44" cy="48" r="1.7" fill="#2a1a14"/><circle cx="56" cy="48" r="1.7" fill="#2a1a14"/>
<circle cx="40.5" cy="54" r="3" fill="#f472b6" opacity="0.28"/><circle cx="59.5" cy="54" r="3" fill="#f472b6" opacity="0.28"/>
<path d="M45.5 55.5 Q50 59.5 54.5 55.5" stroke="#8b3a3a" stroke-width="1.6" fill="none" stroke-linecap="round"/>
${glasses ? '<g fill="none" stroke="#3a2a24" stroke-width="1.3"><circle cx="44" cy="48" r="4.6"/><circle cx="56" cy="48" r="4.6"/><path d="M48.6 48 L51.4 48"/></g>' : ''}
</svg>`;
}

/**
 * Before a mutual yes nobody has a face: a blurred silhouette with a spark, the same drawing for
 * everyone. Only the backdrop tint varies (by the alias's opaque id) so two lanes look different
 * side by side; it says nothing about the person.
 */
function mysteryAvatarSvg(seed, crop = 'portrait') {
  const [bgFrom, bgTo] = pickFor(seed || 'mystery', 'backdrop', AVATAR_BACKDROPS);
  const id = `q${hashString(`mystery|${seed}`).toString(36)}`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${AVATAR_VIEWBOXES[crop] ?? AVATAR_VIEWBOXES.portrait}">
<defs>
<linearGradient id="${id}g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${bgFrom}"/><stop offset="1" stop-color="${bgTo}"/></linearGradient>
<filter id="${id}b" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="4.5"/></filter>
</defs>
<rect width="100" height="100" fill="url(#${id}g)"/>
<g filter="url(#${id}b)" fill="#ffffff" opacity="0.75">
<ellipse cx="50" cy="45" rx="15" ry="17"/>
<path d="M18 100 C18 80 33 71 50 71 C67 71 82 80 82 100 Z"/>
</g>
<path d="M50 33 L53.2 42.8 L63 46 L53.2 49.2 L50 59 L46.8 49.2 L37 46 L46.8 42.8 Z" fill="#ec4899" opacity="0.9"/>
<circle cx="61" cy="35" r="1.8" fill="#ec4899" opacity="0.7"/><circle cx="39" cy="57" r="1.3" fill="#ec4899" opacity="0.6"/>
</svg>`;
}

/** Opaque ids ("m-3f9a1c2e") are what the server sends before a reveal. */
function isMaskedId(seed) {
  return !seed || String(seed).startsWith('m-');
}

const avatarCache = new Map();
const ownPhotos = new Map();   // persona id → /api/photos/<id>, only ever for the signed-in user's own persona

function cachedSvgUrl(key, build) {
  if (!avatarCache.has(key)) {
    avatarCache.set(key, `data:image/svg+xml;charset=utf-8,${encodeURIComponent(build())}`);
  }
  return avatarCache.get(key);
}

// The seeded cast has hand-picked portraits (static/avatars/, "Lorelei" by Lisa Wischofsky via
// DiceBear, CC0), chosen to fit each character. Anyone else (a live-mode user) gets the
// generated avatar below.
const CAST_PORTRAITS = new Set(['maya', 'dev', 'leo', 'pranav', 'sam', 'zara', 'noor', 'tess', 'clara']);

/**
 * Image URL for an <img src>. Generated avatars are data-URIs: safer than injecting markup.
 * A masked (or missing) id always gets the mystery avatar: no portrait before a reveal.
 */
function avatarUrl(seed, crop = 'portrait') {
  if (ownPhotos.has(seed)) return ownPhotos.get(seed);   // your own uploaded photo, on your own screens
  if (isMaskedId(seed)) return cachedSvgUrl(`mystery|${seed ?? ''}|${crop}`, () => mysteryAvatarSvg(String(seed ?? ''), crop));
  const id = String(seed ?? '').toLowerCase();
  // Big profile cards use a zoomed-out copy so the name overlay never sits on the face.
  if (CAST_PORTRAITS.has(id)) return crop === 'face' ? `/avatars/${id}.svg` : `/avatars/${id}-card.svg`;
  return cachedSvgUrl(`${seed}|${crop}`, () => avatarSvg(String(seed), crop));
}

// ---------------------------------------------------------------- 7. the Alpine component

// Runtime objects that must not become reactive (timers, EventSources, the chart).
const runtime = {
  api: createApi(),
  streams: new Map(),   // name → {close}
  pacers: new Map(),    // name → EventPacer
  relayTimers: new Map(), // date_id → countdown timeout for a paused date
  chart: null,
  clock: null,
  retry: null,          // what the error banner's "Try again" re-runs
  objectUrls: new Set(), // blob: URLs for gate photos (fetched once, so a "no" never needs the route again)
  toast: null,          // timer that clears the small confirmation banner
};

function closeStream(name) {
  runtime.streams.get(name)?.close();
  runtime.streams.delete(name);
}

function stopPacer(name) {
  runtime.pacers.get(name)?.stop();
  runtime.pacers.delete(name);
}

function clearRelayTimer(dateId) {
  clearTimeout(runtime.relayTimers.get(dateId));
  runtime.relayTimers.delete(dateId);
}

function stopEverything() {
  for (const dateId of [...runtime.relayTimers.keys()]) clearRelayTimer(dateId);
  for (const name of [...runtime.streams.keys()]) closeStream(name);
  for (const name of [...runtime.pacers.keys()]) stopPacer(name);
  runtime.chart?.destroy();
  runtime.chart = null;
  for (const url of runtime.objectUrls) URL.revokeObjectURL(url);
  runtime.objectUrls.clear();
}

/**
 * A date lane. Until a `reveal`, `partner` holds only what the server sends before a mutual yes:
 * the alias ("Match A"), the opaque id, an age band and the paper headline.
 */
function newLane(dateId, index, candidate) {
  const anonId = candidate?.persona_id ?? null;
  return {
    id: dateId,
    index,
    color: LANE_COLORS[index % LANE_COLORS.length],
    pick: candidate?.pick ?? (index === 0 ? 'paper' : 'twin'),
    partner: {
      anonId,                  // the id the stream uses for this person (speaker, votes, evidence)
      id: anonId,              // the id used for the picture: the real one only after a reveal
      name: candidate?.name ?? `Date ${index + 1}`,
      alias: candidate?.name ?? `Date ${index + 1}`,
      ageBand: candidate?.age_band ?? null,
      age: candidate?.age ?? null,
      job: candidate?.job ?? '',
      city: candidate?.city ?? '',
      headline: candidate?.headline ?? null,
      revealed: false,
    },
    paperScore: candidate?.paper_score ?? null,
    state: 'waiting',          // waiting | running | awaiting_human | done
    turn: 0,
    chemistry: null,
    feed: [],                  // everything the curtain shows, in order
    handshake: null,
    pause: null,               // {turn, checkpoint, question, chips, deadline_s, endsAt, sent, answer}
    checkpoints: [],           // `checkpoint` events: both humans' answers (curtain shows both)
    learned: [],               // `learned` events: what the companion picked up from this date's questions
    gate: null,                // the photo gate: {question, chips, summary, ..., endsAt, sent, photo}
    gateAnswer: null,          // `photo_answer`: both humans' answers and whether they met
    verdict: null,
    showTranscript: false,     // product view: the date is readable only after a mutual yes
    error: null,
  };
}

/** Which card a pause belongs to. Checkpoints 1–3 ask the same thing on every date, so one card
 *  answers them all; the final one is about one specific person, so each date gets its own. */
function checkpointKey(lane) {
  const pause = lane.pause;
  if (!pause) return null;
  if (pause.checkpoint == null) return `q:${pause.question}`;
  return pause.checkpoint === FINAL_CHECKPOINT ? `c${pause.checkpoint}:${lane.id}` : `c${pause.checkpoint}`;
}

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

document.addEventListener('alpine:init', () => {
  Alpine.data('sparkMirror', () => ({
    // ---- app-wide
    screen: 'landing',         // landing | onboarding | twin | matches | dates | final
    mode: 'checking',          // checking | replay | live | offline
    fixtureMode: FIXTURE_MODE,
    notice: null,              // {text, canRetry} shown as a friendly banner
    busy: false,
    speed: '1x',
    curtainOpen: false,
    now: Date.now(),           // ticks for countdowns

    // ---- landing
    demoHumans: [],
    human: null,

    // ---- onboarding
    chat: [],
    formingTraits: [],
    accuracy: 0,
    companionTyping: false,
    onboardingDone: false,
    formingDealbreakers: [],   // shown as the chat reaches them
    dealbreakers: [],          // every dealbreaker heard so far (kept even if onboarding is skipped)

    // ---- twin card
    twinView: null,            // {paper, twin, gaps, dealbreakers}

    // ---- matches
    matches: [],
    showFiltered: false,

    // ---- dates
    lanes: [],
    thread: [],                // the companion's chat on the dates screen: {key, text, chips, answer, closed}
    relayDrafts: {},           // date_id → free-text answer being typed
    relayAnswers: {},          // checkpointKey → the human's answer, reused for the other date

    // ---- accounts
    account: { user: null },
    authForm: { name: '', email: '', password: '', birthdate: '', acceptTerms: false, acceptPhotoCheck: false },
    loginForm: { email: '', password: '' },
    profileForm: emptyProfileForm(),
    chipDrafts: { self_traits: '', values: '', interests: '' },
    formError: '',
    formBusy: false,
    menuOpen: false,
    deleteOpen: false,
    toastText: '',
    selfieNote: '',
    // the signed-in user's own companion chat (live mode)
    companionDraft: '',
    companionReady: false,
    companionError: '',
    companionSending: false,
    companionFor: null,

    // shared helpers exposed to the template
    CLASH_LABELS, CLASH_EXPLAINERS, GUARDRAIL_LABELS, PICK_LABELS, DIRECTOR_ICONS, TOTAL_TURNS, MAX_RELAY_TEXT,
    SCENES, TOTAL_CHECKPOINTS, FINAL_CHECKPOINT, CHECKPOINT_LABELS, GENDERS, FACT_QUESTIONS, FORM_FACT_QUESTIONS, RELATIONSHIP_GOALS, PROFILE_CHIP_GROUPS, MAX_PHOTOS, MAX_CHIPS, MAX_CHIP_CHARS,

    init() {
      runtime.clock = setInterval(() => { this.now = Date.now(); }, 250);
      this.loadLanding();
    },

    // ============================================================ landing

    async loadLanding() {
      try {
        const health = await runtime.api.getJson('/api/health');
        this.mode = health.mode === 'live' ? 'live' : 'replay';
        this.demoHumans = await runtime.api.getJson('/api/demo-humans');
        this.loadAccount();
      } catch (error) {
        this.mode = 'offline';
        const hint = this.fixtureMode ? '' : ' · Start the server, or open this page with ?fixture=1 to use sample data.';
        this.showError(error.message + hint, () => this.loadLanding());
      }
    },

    get modeBadge() {
      if (this.fixtureMode) return { text: 'Fixture data', tone: 'violet' };
      return {
        checking: { text: 'Connecting…', tone: 'stone' },
        replay: { text: 'Replay · recorded AI runs', tone: 'amber' },
        live: { text: 'Live · AI running now', tone: 'emerald' },
        offline: { text: 'Offline', tone: 'rose' },
      }[this.mode];
    },

    pickHuman(person) {
      this.human = person;
      this.startOnboarding();
    },

    // ============================================================ onboarding

    startOnboarding() {
      Object.assign(this, {
        screen: 'onboarding', chat: [], formingTraits: [], formingDealbreakers: [], dealbreakers: [],
        accuracy: 0, onboardingDone: false,
      });
      const pacer = new EventPacer(
        event => this.applyOnboardingEvent(event),
        onboardingEventDelay,
        () => SPEEDS[this.speed],
        next => { this.companionTyping = next?.type === 'message' && normalizeChatMessage(next.payload).role === 'companion'; },
      );
      runtime.pacers.set('onboarding', pacer);
      const stream = runtime.api.openStream(
        `/api/onboarding/${encodeURIComponent(this.human.id)}/stream`,
        ONBOARDING_EVENTS,
        event => {
          // The whole replay has arrived; close now so the browser does not reconnect and replay it twice.
          if (event.type === 'done' || event.type === 'error') closeStream('onboarding');
          // Dealbreakers are user-owned facts, not animation: record them on arrival so the
          // twin card has them even if the judge skips the chat.
          if (event.type === 'dealbreaker') this.rememberDealbreaker(event.payload.label);
          pacer.push(event);
        },
        () => this.onOnboardingConnectionLost(),
      );
      runtime.streams.set('onboarding', stream);
    },

    applyOnboardingEvent({ type, payload }) {
      if (type === 'message') {
        this.chat.push(normalizeChatMessage(payload));
        this.scrollToBottom('[data-scroll="chat"]');
      } else if (type === 'trait') {
        this.formingTraits.push(payload.trait ?? payload);
      } else if (type === 'dealbreaker') {
        this.formingDealbreakers.push(payload.label);
      } else if (type === 'accuracy') {
        this.accuracy = normalizeAccuracy(payload);
      } else if (type === 'done') {
        this.onboardingDone = true;
      } else if (type === 'error') {
        this.showError(payload.message ?? 'The companion hit a problem.', () => this.startOnboarding());
      }
    },

    rememberDealbreaker(label) {
      if (label && !this.dealbreakers.includes(label)) this.dealbreakers.push(label);
    },

    onOnboardingConnectionLost() {
      if (this.onboardingDone) return;
      this.showError('Lost the connection to your companion.', () => this.startOnboarding());
    },

    /** Skip straight to the twin card; the twin is already built server-side for demo humans. */
    skipOnboarding() {
      closeStream('onboarding');
      stopPacer('onboarding');
      this.companionTyping = false;
      this.goToTwin();
    },

    get accuracyLabel() {
      if (this.accuracy >= 80) return 'Your twin sounds like you';
      if (this.accuracy >= 45) return 'Getting there';
      return 'Still learning';
    },

    // ============================================================ twin card

    async goToTwin() {
      stopPacer('onboarding');
      await this.withBusy(async () => {
        this.twinView = await runtime.api.getJson(`/api/twin/${encodeURIComponent(this.human.id)}`);
        // The server's list (labels) is authoritative; merge it with what the chat already showed.
        for (const label of this.twinView.dealbreakers ?? []) this.rememberDealbreaker(label);
        this.screen = 'twin';
      }, () => this.goToTwin());
    },

    /** "That's not me": the trait is flagged for re-testing, never deleted. Evidence decides. */
    async disputeTrait(trait) {
      try {
        const reply = await runtime.api.postJson(
          `/api/twin/${encodeURIComponent(this.human.id)}/dispute`, { trait: trait.name });
        trait.status = reply?.trait?.status ?? 'disputed';
      } catch (error) {
        this.showError(`Couldn't flag "${trait.name}": ${error.message}`);
      }
    },

    confidencePercent(trait) {
      return Math.round((trait.confidence ?? 0) * 100);
    },

    // ============================================================ matches

    async goToMatches() {
      await this.withBusy(async () => {
        this.matches = await runtime.api.getJson(`/api/matches/${encodeURIComponent(this.human.id)}`);
        this.showFiltered = false;
        this.screen = 'matches';
      }, () => this.goToMatches());
    },

    /** Eligible and handshake-blocked candidates, in the server's paper-score order. */
    get rankedMatches() {
      return this.matches.filter(m => m.status !== 'filtered_preferences');
    },

    get filteredMatches() {
      return this.matches.filter(m => m.status === 'filtered_preferences');
    },

    get datesPossible() {
      return this.matches.some(m => m.pick);
    },

    get sendButtonLabel() {
      const count = this.matches.filter(m => m.pick).length;
      return count === 1 ? 'Send my twin on a date' : `Send my twin on ${count} dates`;
    },

    /** Heading above a candidate's twin_reasons: they explain the Twin's pick, and low twin scores. */
    reasonHeading(match) {
      if (match.pick === 'twin') return `Why your twin picked ${match.name}`;
      if ((match.twin_score ?? 100) < 50) return `Why your twin has doubts about ${match.name}`;
      return 'How your twins fit';
    },

    /** "+12 Maya needs a plan; Pranav makes one" → {points: "+12", text: "...", positive: true} */
    splitReason(reason) {
      const match = /^([+-]\d+)\s+(.*)$/.exec(reason);
      if (!match) return { points: '', text: reason, positive: true };
      return { points: match[1], text: match[2], positive: !match[1].startsWith('-') };
    },

    // ============================================================ dates

    async sendOnDates() {
      await this.withBusy(async () => {
        const { date_ids: dateIds } = await runtime.api.postJson('/api/dates', { persona_id: this.human.id });
        if (!Array.isArray(dateIds) || dateIds.length === 0) throw new Error('No dates could be arranged.');
        this.startDates(dateIds);
      }, () => this.sendOnDates());
    },

    startDates(dateIds) {
      // The contract returns [paper_pick, twin_pick] (or just one id when only one candidate is
      // eligible); pre-fill each lane from its match card.
      const picks = ['paper', 'twin'];
      this.lanes = dateIds.map((id, i) => newLane(id, i, this.matches.find(m => m.pick === picks[i])));
      this.relayDrafts = Object.fromEntries(dateIds.map(id => [id, '']));
      this.relayAnswers = {};
      this.thread = [];
      this.screen = 'dates';
      this.$nextTick(() => {
        runtime.chart?.destroy();
        runtime.chart = createChemistryChart(document.getElementById('chemistry-chart'), this.lanes);
      });

      const finished = new Set(); // lanes whose final event has *arrived* (not necessarily shown yet)
      for (const lane of this.lanes) {
        runtime.pacers.set(lane.id, new EventPacer(
          event => this.applyDateEvent(lane, event), dateEventDelay, () => SPEEDS[this.speed]));
      }
      const stream = runtime.api.openStream(
        `/api/dates/stream?ids=${dateIds.map(encodeURIComponent).join(',')}`,
        DATE_EVENTS,
        event => this.receiveDateEvent(event, finished),
        () => {
          if (finished.size < this.lanes.length) this.showError('Lost the connection to the dates. Refresh to try again.');
        },
      );
      runtime.streams.set('dates', stream);
    },

    /** Route an arriving event to its lane's pacer; close the stream once every date has ended. */
    receiveDateEvent(event, finished) {
      const lane = this.lanes.find(l => l.id === event.date_id);
      if (!lane) {
        if (event.type === 'error') this.showError(event.payload.message ?? 'The dates hit a problem.');
        return;
      }
      // A verdict with an intro is followed by the `reveal`, so the stream must stay open for it.
      const endsDate = event.type === 'error' || event.type === 'reveal'
        || (event.type === 'verdict' && !event.payload.intro_unlocked)
        || (event.type === 'status' && event.payload.state === 'done');
      if (endsDate) finished.add(lane.id);
      if (finished.size === this.lanes.length) closeStream('dates');
      runtime.pacers.get(lane.id)?.push(event);
    },

    applyDateEvent(lane, { type, payload }) {
      const handlers = {
        status: () => this.applyStatus(lane, payload),
        handshake: () => { lane.handshake = payload; },
        director: () => markDirectorTurn(runtime.chart, payload.turn, payload.kind),
        turn: () => this.applyTurn(lane, payload),
        guardrail: () => {}, // curtain-only: the feed entry below is all it needs
        pause: () => this.startRelay(lane, payload),
        resume: () => {
          clearRelayTimer(lane.id);
          lane.state = 'running';
          lane.pause = null;
        },
        checkpoint: () => { lane.checkpoints.push(payload); },
        learned: () => this.applyLearned(lane, payload),
        vote: () => {}, // curtain-only; the verdict repeats the votes for the product view
        photo_gate: () => this.startGate(lane, payload),
        photo_answer: () => this.applyPhotoAnswer(lane, payload),
        verdict: () => {
          lane.verdict = payload;
          lane.state = 'done';
          // The headline number is the verdict's composite score, not the last per-turn point.
          if (payload.chemistry_score != null) lane.chemistry = payload.chemistry_score;
          plotFinalChemistry(runtime.chart, lane.index, payload.chemistry_score);
        },
        reveal: () => this.applyReveal(lane, payload),
        error: () => {
          lane.error = payload.message ?? 'Something went wrong on this date.';
          lane.state = 'done';
        },
      };
      handlers[type]?.();
      if (type === 'status') return; // status only drives the lane header, it has no feed card
      lane.feed.push({ key: `${type}-${lane.feed.length}`, type, payload });
      this.scrollToBottom(`[data-scroll="lane-${lane.index}"]`);
    },

    applyStatus(lane, payload) {
      // Before a reveal the server sends only {id: "m-…", name: alias, city: null}.
      if (payload.partner && !lane.partner.revealed) {
        const { id, name } = payload.partner;
        lane.partner = { ...lane.partner, anonId: id ?? lane.partner.anonId, id: id ?? lane.partner.id,
          name: name ?? lane.partner.name, alias: name ?? lane.partner.alias };
      }
      if (payload.paper_score != null) lane.paperScore = payload.paper_score;
      // A finished lane never goes back. "done" from status alone (handshake failed, so no
      // verdict) still ends the lane.
      if (payload.state && lane.state !== 'done') lane.state = payload.state;
    },

    applyTurn(lane, payload) {
      lane.turn = payload.turn;
      lane.chemistry = payload.chemistry;
      plotChemistry(runtime.chart, lane.index, payload.turn, payload.chemistry);
    },

    /**
     * A mutual yes: the server unmasks this one person. The lane, its match card and the chart
     * legend switch from the alias to the real name and portrait.
     */
    applyReveal(lane, payload) {
      lane.partner = {
        ...lane.partner,
        id: payload.id, name: payload.name, age: payload.age ?? null, job: payload.job ?? '',
        city: payload.city ?? '', headline: payload.headline ?? lane.partner.headline, revealed: true,
      };
      const match = this.matches.find(m => m.persona_id === payload.persona_id);
      if (match) Object.assign(match, { name: payload.name, age: payload.age, revealedId: payload.id });
      renameChartLane(runtime.chart, lane.index, `${payload.name} · ${PICK_LABELS[lane.pick] ?? 'date'}`);
    },

    // ---- the companion's check-ins (a date pauses; the human just sees their companion chatting)

    /** What the companion picked up: kept on the lane for the curtain, and added to the twin card. */
    applyLearned(lane, payload) {
      lane.learned.push(payload);
      const known = this.twinView?.learned;
      if (!known || (known[0]?.question === payload.question && known[0]?.answer === payload.answer)) return;
      known.unshift({ question: payload.question, answer: payload.answer, kind: payload.kind, at: new Date().toISOString() });
    },

    threadEntry(key) {
      return this.thread.find(entry => entry.key === key) ?? null;
    },

    /** The date lane whose pause this thread entry is waiting on (null once it is answered). */
    openLaneFor(entry) {
      return this.lanes.find(lane => lane.pause && !lane.pause.sent && checkpointKey(lane) === entry.key) ?? null;
    },

    entryOpen(entry) {
      return entry.answer == null && !entry.closed && Boolean(this.openLaneFor(entry));
    },

    get pausedLanes() {
      return this.lanes.filter(lane => lane.pause);
    },

    /**
     * Only the final checkpoint ("would you want to meet them?") is an explicit card: it is a
     * decision about one person, so one card per date. Every other question (check-ins 1–3 and the
     * twin's own asks) reaches the human as a chat bubble in the companion thread.
     */
    get relayCards() {
      return this.pausedLanes.filter(lane => this.isFinalCheckpoint(lane) && !lane.pause.sent);
    },

    get threadVisible() {
      return this.thread.length > 0;
    },

    isFinalCheckpoint(lane) {
      return lane.pause?.checkpoint === FINAL_CHECKPOINT;
    },

    /** "Checkpoint 2 of 4 · The rain"; older streams without a number get a plain heading. */
    checkpointHeading(pause) {
      if (!pause?.checkpoint) return 'Quick check-in';
      const label = CHECKPOINT_LABELS[pause.checkpoint];
      return `Checkpoint ${pause.checkpoint} of ${TOTAL_CHECKPOINTS}${label ? ` · ${label}` : ''}`;
    },

    /** Your side of each checkpoint so far, for the lane card ("1 · Ask them to remake it"). */
    myCheckpointAnswers(lane) {
      return lane.checkpoints.map(cp => {
        const mine = (cp.answers ?? []).find(a => a.side === 'a');
        return { checkpoint: cp.checkpoint, answer: mine?.answer ?? '', source: mine?.source ?? 'human' };
      });
    },

    sourceLabel(source) {
      return { human: 'answered', timeout: 'no answer · persona used', persona: 'from their profile' }[source] ?? source;
    },

    valenceTone(valence) {
      const v = Number(valence);
      if (!Number.isFinite(v) || v === 0) return 'neutral';
      return v > 0 ? 'positive' : 'negative';
    },

    secondsLeft(lane) {
      const ask = this.activeAsk(lane);
      if (!ask) return 0;
      return Math.max(0, Math.ceil((ask.endsAt - this.now) / 1000));
    },

    /**
     * The UI owns the relay countdown: the server reaches a pause long before the pacer shows it,
     * so the clock starts only when the question is actually on screen.
     */
    startRelay(lane, payload) {
      const deadlineMs = (payload.deadline_s ?? 0) * 1000;
      lane.state = 'awaiting_human';
      lane.pause = { ...payload, endsAt: Date.now() + deadlineMs, sent: false, answer: '' };
      clearRelayTimer(lane.id);
      const key = checkpointKey(lane);
      if (!this.isFinalCheckpoint(lane) && !this.threadEntry(key)) {
        // One companion bubble per question, even when both dates ask it.
        this.thread.push({ key, text: payload.question, chips: [...(payload.chips ?? [])], answer: null, closed: false });
        this.scrollToBottom('[data-scroll="thread"]');
      }
      // Already answered on the other date: the human told us once, don't ask again.
      const known = this.relayAnswers[key];
      if (known) {
        this.sendRelayAnswer(lane, known);
        return;
      }
      if (this.threadEntry(key)?.closed) {   // the other date already waited this question out
        lane.pause.sent = true;
        this.postRelay(lane, { answer: '', timeout: true });
        return;
      }
      runtime.relayTimers.set(lane.id, setTimeout(() => this.relayTimedOut(lane), deadlineMs));
    },

    /** No answer in time: tell the server, which resumes the date on the twin's stored persona. */
    relayTimedOut(lane) {
      runtime.relayTimers.delete(lane.id);
      if (!lane.pause || lane.pause.sent) return;
      lane.pause.sent = true;
      const entry = this.threadEntry(checkpointKey(lane));
      if (entry && entry.answer == null) entry.closed = true;
      this.postRelay(lane, { answer: '', timeout: true });
    },

    /** The human answered on `lane`'s card: deliver it to every date waiting on that checkpoint. */
    answerRelay(lane, answer) {
      const text = (answer ?? '').trim().slice(0, MAX_RELAY_TEXT);
      if (!text || !lane.pause || lane.pause.sent) return;
      const key = checkpointKey(lane);
      this.relayAnswers[key] = text;
      this.relayDrafts[lane.id] = '';
      const entry = this.threadEntry(key);
      if (entry) {
        entry.answer = text;
        this.scrollToBottom('[data-scroll="thread"]');
      }
      for (const waiting of this.pausedLanes) {
        if (checkpointKey(waiting) === key && !waiting.pause.sent) {
          this.sendRelayAnswer(waiting, text);
        }
      }
    },

    sendRelayAnswer(lane, text) {
      clearRelayTimer(lane.id);
      lane.pause.sent = true;
      lane.pause.answer = text;
      this.postRelay(lane, { answer: text });
    },

    async postRelay(lane, body, slot = 'pause') {
      try {
        await runtime.api.postJson(`/api/relay/${encodeURIComponent(lane.id)}/answer`, body);
      } catch (error) {
        // Let the judge answer again; without an answer the date would stay paused forever.
        if (lane[slot]) lane[slot].sent = false;
        this.showError(`Your answer didn't reach the date: ${error.message}`);
      }
    },

    // ---- the photo gate (after both twins said yes: each human sees the other's photo, no name)

    /** The ask currently on screen for a lane: its photo gate if one is open, else a checkpoint. */
    activeAsk(lane) {
      return lane.gate && !lane.gateAnswer ? lane.gate : lane.pause;
    },

    get openGateLanes() {
      return this.lanes.filter(lane => lane.gate && !lane.gateAnswer);
    },

    startGate(lane, payload) {
      const deadlineMs = (payload.deadline_s ?? 45) * 1000;
      lane.state = 'awaiting_human';
      lane.gate = { ...payload, endsAt: Date.now() + deadlineMs, sent: false, choice: null, photo: null, photoFailed: false };
      clearRelayTimer(lane.id);
      runtime.relayTimers.set(lane.id, setTimeout(() => this.gateTimedOut(lane), deadlineMs));
      this.loadGatePhoto(lane, payload.photo_url);
    },

    /** Fetch the photo once and show a blob: URL. The route 404s after a "no", so nothing re-reads it. */
    async loadGatePhoto(lane, url) {
      try {
        const response = await fetch(url, { credentials: 'same-origin' });
        if (!response.ok) throw new Error(`photo ${response.status}`);
        const blobUrl = URL.createObjectURL(await response.blob());
        runtime.objectUrls.add(blobUrl);
        if (lane.gateAnswer && !lane.gateAnswer.met) {      // answered "no" while it loaded
          URL.revokeObjectURL(blobUrl);
          return;
        }
        lane.gate.photo = blobUrl;
      } catch {
        if (lane.gate) lane.gate.photoFailed = true;
      }
    },

    answerGate(lane, chip) {
      if (!lane.gate || lane.gate.sent) return;
      clearRelayTimer(lane.id);
      lane.gate.sent = true;
      lane.gate.choice = chip;
      this.postRelay(lane, { answer: chip }, 'gate');
    },

    gateTimedOut(lane) {
      runtime.relayTimers.delete(lane.id);
      if (!lane.gate || lane.gate.sent || lane.gateAnswer) return;
      lane.gate.sent = true;
      this.postRelay(lane, { answer: '', timeout: true }, 'gate');
    },

    applyPhotoAnswer(lane, payload) {
      clearRelayTimer(lane.id);
      lane.gateAnswer = payload;
      lane.state = 'running';
      if (lane.gate && !payload.met && lane.gate.photo) {   // a no shares nothing: let go of the photo too
        URL.revokeObjectURL(lane.gate.photo);
        runtime.objectUrls.delete(lane.gate.photo);
        lane.gate.photo = null;
      }
    },

    /** Before a reveal the server leaves "[their job]" / "[their city]" in text; read it as plain words. */
    softenMasks(text) {
      return String(text ?? '').replaceAll('an [their job]', 'their job').replaceAll('[their job]', 'their job').replaceAll('[their city]', 'their city');
    },

    /** Your side of the gate: 'yes' | 'no' | 'timeout' | null (no gate on this date). */
    myGateOutcome(lane) {
      const mine = (lane.gateAnswer?.answers ?? []).find(a => a.side === 'a');
      if (!mine) return null;
      if (mine.chip === 0) return 'yes';
      return mine.source === 'timeout' ? 'timeout' : 'no';
    },

    gatePassed(lane) {
      return Boolean(lane.gateAnswer) && !lane.gateAnswer.met;
    },

    /** One plain sentence about how the gate ended, for the lane card and the final screen. */
    gateOutcomeText(lane) {
      if (!lane.gateAnswer) return '';
      if (lane.gateAnswer.met) return 'You both said yes.';
      const mine = this.myGateOutcome(lane);
      if (mine === 'timeout') return "You didn't answer in time, so nothing was shared. We never say yes for you.";
      if (mine === 'no') return 'You passed after seeing their photo, so nothing was shared. That call is always yours.';
      return 'They passed, so nothing was shared.';
    },

    // ---- product-side helpers

    get datesHeadline() {
      if (this.allDatesDone) return 'Your twin is back';
      return this.lanes.length === 1 ? 'Your twin is on a date right now' : `Your twin is on ${this.lanes.length} dates right now`;
    },

    /** The results screen needs at least one verdict; a date can also end early on an error. */
    get anyVerdict() {
      return this.lanes.some(lane => lane.verdict);
    },

    get allDatesDone() {
      return this.lanes.length > 0 && this.lanes.every(lane => lane.state === 'done');
    },

    laneStatusText(lane) {
      if (lane.error) return 'Something went wrong on this date';
      if (lane.handshake && !lane.handshake.passed) return `Called off by the handshake: ${lane.handshake.failed_on}`;
      return {
        waiting: 'Getting ready…',
        running: lane.turn ? `Turn ${lane.turn} of ${TOTAL_TURNS} · ${sceneFor(lane.turn).label}` : 'Saying hello…',
        // Only the photo check and the final "meet them?" are announced; every other pause
        // looks like the date carrying on while your companion chats with you.
        awaiting_human: lane.gate && !lane.gateAnswer
          ? 'Both twins said yes · waiting for your answer'
          : this.isFinalCheckpoint(lane)
          ? 'The date is over · waiting for your answer'
          : lane.turn ? `Turn ${lane.turn} of ${TOTAL_TURNS} · ${sceneFor(lane.turn).label}` : 'Saying hello…',
        done: 'Date finished',
      }[lane.state] ?? lane.state;
    },

    /** True only for decisions about the date itself (photo check, final "meet them?"). */
    laneNeedsYou(lane) {
      return lane.state === 'awaiting_human' && Boolean((lane.gate && !lane.gateAnswer) || this.isFinalCheckpoint(lane));
    },

    /** The green "live" dot: running, or paused for a casual question (which must not look paused). */
    laneIsLive(lane) {
      return lane.state === 'running' || (lane.state === 'awaiting_human' && !this.laneNeedsYou(lane));
    },

    laneProgress(lane) {
      if (lane.state === 'done') return 100;
      return Math.round((lane.turn / TOTAL_TURNS) * 100);
    },

    /** 'done' | 'now' | 'next' for the three-scene stepper on a lane card. */
    sceneState(lane, scene) {
      if (lane.state === 'done' || lane.turn > scene.to) return 'done';
      if (lane.turn >= scene.from) return 'now';
      return 'next';
    },

    /** "30s · Your profile's pick": what a masked match card may say about the person. */
    maskedLine(person, pick) {
      const age = person?.revealed ? null : (person?.ageBand ?? person?.age_band);
      return [age && `In their ${age}`, PICK_LABELS[pick]].filter(Boolean).join(' · ');
    },

    nameOf(lane, personaId) {
      if (personaId === this.human?.id) return this.human.name;
      if (personaId === lane.partner.anonId || personaId === lane.partner.id) return lane.partner.name;
      return personaId ? personaId.charAt(0).toUpperCase() + personaId.slice(1) : 'Someone';
    },

    /** After a reveal, text that still says the alias ("I'm Match C") reads with the real name. */
    unmask(lane, text) {
      const { revealed, alias, name, job, city } = lane.partner;
      if (!revealed || !alias || !text) return text ?? '';
      // The server blanks the job and city before a reveal (app/privacy.py); put them back.
      return String(text).replace(new RegExp(`\\b${escapeRegExp(alias)}\\b`, 'g'), name)
        .replaceAll('[their job]', (job || 'their job').toLowerCase())
        .replaceAll('[their city]', city || 'their city');
    },

    /** The date as the two humans may read it after a mutual yes: scenes and speech only. */
    transcript(lane) {
      return lane.feed
        .filter(item => item.type === 'turn' || (item.type === 'director' && item.payload.kind !== 'scene_change'))
        .map(item => (item.type === 'turn'
          ? { key: item.key, kind: 'turn', turn: item.payload.turn, mine: this.isSelf(item.payload.speaker),
              speaker: this.nameOf(lane, item.payload.speaker), text: this.unmask(lane, item.payload.speech),
              scene: item.payload.turn === sceneFor(item.payload.turn).from ? sceneFor(item.payload.turn) : null }
          : { key: item.key, kind: 'director', icon: DIRECTOR_ICONS[item.payload.kind] ?? '🎬',
              text: this.unmask(lane, item.payload.text) }));
    },

    /**
     * After a date without an intro, the human reads only their own twin's side: its vote reason
     * and the moments *it* said. Never the other person's words, nor how they voted.
     */
    myReflection(lane) {
      const verdict = lane.verdict;
      if (!verdict) return null;
      const mine = id => this.isSelf(id);
      const finalCheck = lane.checkpoints.find(cp => cp.checkpoint === FINAL_CHECKPOINT);
      const myFinal = (finalCheck?.answers ?? []).find(a => a.side === 'a');
      return {
        vote: (verdict.votes ?? []).find(v => mine(v.persona_id)) ?? null,
        evidence: (verdict.evidence ?? []).filter(e => mine(e.speaker)),
        iSaidNo: Number(myFinal?.valence) < 0,
      };
    },

    toggleTranscript(lane) {
      lane.showTranscript = !lane.showTranscript;
    },

    isSelf(personaId) {
      return personaId === this.human?.id;
    },

    /** Known tags get a meaning colour; anything new from the backend is a neutral chip. */
    tagTone(tag) {
      const key = String(tag ?? '').toUpperCase();
      if (POSITIVE_TAGS.has(key)) return 'positive';
      if (NEGATIVE_TAGS.has(key)) return 'negative';
      if (MIRROR_TAGS.has(key)) return 'mirror';
      return 'neutral';
    },

    /** "SELF_DISCLOSURE" / "self-disclosure" → "self disclosure". */
    tagLabel(tag) {
      return String(tag ?? '').toLowerCase().replace(/[_-]+/g, ' ').trim() || 'signal';
    },

    /**
     * "Why this score": verdict.components as [{key, label, value}], numeric entries only.
     * Absent or empty (older fixtures/recordings) → [] and the template renders nothing.
     */
    scoreParts(verdict) {
      const parts = verdict?.components;
      if (!parts || typeof parts !== 'object') return [];
      return Object.entries(parts)
        .filter(([, value]) => Number.isFinite(Number(value)))
        .map(([key, value]) => ({
          key,
          label: COMPONENT_LABELS[key] ?? this.tagLabel(key),
          value: Math.max(0, Math.min(100, Math.round(Number(value)))),
        }));
    },

    /** verdict.metrics as one compact line, e.g. "lsm 0.82 · followup rate 0.40". */
    metricsLine(verdict) {
      const metrics = verdict?.metrics;
      if (!metrics || typeof metrics !== 'object') return '';
      return Object.entries(metrics)
        .filter(([, value]) => Number.isFinite(Number(value)))
        .map(([key, value]) => `${this.tagLabel(key)} ${Number(value).toFixed(2)}`)
        .join(' · ');
    },

    // ---- profile helpers (dating-card details)

    avatarUrl,

    /** "Product designer · Lisbon": whatever of job/city we know, so partial data still reads well. */
    profileLine(person) {
      return [person?.job, person?.city].filter(Boolean).join(' · ');
    },

    /** "Maya, 29" when the age is known, else just the name. */
    nameAge(person) {
      if (!person) return '';
      return person.age ? `${person.name}, ${person.age}` : person.name;
    },

    signedDelta(value) {
      const n = Number(value ?? 0);
      return `${n > 0 ? '+' : ''}${n.toFixed(2)}`;
    },

    roundScore(value) {
      return value == null ? '–' : Math.round(value);
    },

    // ============================================================ final

    goToFinal() {
      this.screen = 'final';
    },

    /** Paper rank vs chemistry rank: the payoff of the whole demo. */
    get finalSummary() {
      const dated = this.lanes.filter(lane => lane.verdict);
      const paperPick = this.lanes.find(lane => lane.pick === 'paper');
      const twinPick = this.lanes.find(lane => lane.pick === 'twin');
      const byPaper = [...dated].sort((a, b) => b.verdict.paper_score - a.verdict.paper_score);
      const byChemistry = [...dated].sort((a, b) => b.verdict.chemistry_score - a.verdict.chemistry_score);
      const paperMissed = Boolean(twinPick?.verdict?.intro_unlocked && !paperPick?.verdict?.intro_unlocked);
      const intros = dated.filter(lane => lane.verdict.intro_unlocked);
      return { paperPick, twinPick, byPaper, byChemistry, paperMissed, intros, ...this.finalHeadlines(paperPick, twinPick, paperMissed, intros) };
    },

    /**
     * Two-line headline; copes with a single date (only one candidate was eligible). Names are
     * aliases unless that person was revealed by a mutual yes.
     */
    finalHeadlines(paperPick, twinPick, paperMissed, intros) {
      const lines = [];
      if (paperPick) lines.push(`Your profile picked ${paperPick.partner.name}.`);
      if (twinPick) lines.push(`Your twin picked ${twinPick.partner.name}.`);
      let subline = 'No intro this time, and now you know why.';
      if (paperMissed) subline = 'The app found the match the paper missed.';
      else if (intros.length) subline = 'Your twin found someone worth meeting.';
      // The proof that the date adds something trait matching can't: a high twin fit that failed.
      const twinPassed = twinPick && this.gatePassed(twinPick);   // the date went well; the human said no to the photo
      if (twinPassed) subline = 'Your twin found a match. You saw them and decided it was not for you. That call is always yours.';
      const twinFailed = twinPick?.verdict && !twinPick.verdict.intro_unlocked && !twinPassed;
      const traitNote = twinFailed
        ? `Trait matching rated ${twinPick.partner.name} highly; the date showed why not.`
        : '';
      return { lines, subline, traitNote };
    },

    // ============================================================ controls

    setSpeed(speed) {
      this.speed = speed;
      for (const pacer of runtime.pacers.values()) pacer.retime();
    },

    get speedControlVisible() {
      return this.screen === 'onboarding' || this.screen === 'dates';
    },

    /** During onboarding the curtain has no lanes to show; lifting it annotates the chat instead. */
    get curtainAvailable() {
      return this.screen === 'onboarding' || this.screen === 'dates' || this.screen === 'final';
    },

    get splitView() {
      return this.curtainOpen && (this.screen === 'dates' || this.screen === 'final');
    },

    /** "why I asked" line under a companion bubble; '' when the replay has no annotations. */
    whyAsked(line) {
      const parts = [line.reveals && `Reveals: ${line.reveals}`, line.basis].filter(Boolean);
      if (line.probe) parts.unshift(`Probe: ${this.tagLabel(line.probe)}`);
      return parts.join(' · ');
    },

    toggleCurtain() {
      this.curtainOpen = !this.curtainOpen;
      // Chart.js measures on resize; nudge it once the panel is visible.
      this.$nextTick(() => runtime.chart?.resize());
    },

    restart() {
      stopEverything();
      Object.assign(this, {
        screen: 'landing', human: null, chat: [], formingTraits: [], accuracy: 0, onboardingDone: false,
        formingDealbreakers: [], dealbreakers: [],
        twinView: null, matches: [], lanes: [], thread: [], relayDrafts: {}, relayAnswers: {},
        curtainOpen: false, notice: null, menuOpen: false, deleteOpen: false, formError: '',
      });
      if (this.mode === 'offline') this.loadLanding();
    },

    // ============================================================ accounts

    /** Pick up an existing session. Only asked when this browser signed in before (no needless 401). */
    async loadAccount() {
      let hinted = false;
      try {
        hinted = localStorage.getItem(SIGNED_IN_HINT) === '1';
      } catch {
        // Storage blocked: stay signed out in the UI; the cookie still works once they sign in.
      }
      if (!hinted || FIXTURE_MODE) return;
      try {
        this.setUser((await accountRequest('GET', '/api/me')).user);
      } catch {
        this.setUser(null);
      }
    },

    setUser(user) {
      this.account.user = user ?? null;
      try {
        if (user) localStorage.setItem(SIGNED_IN_HINT, '1');
        else localStorage.removeItem(SIGNED_IN_HINT);
      } catch {
        // Storage blocked: nothing to remember.
      }
      ownPhotos.clear();
      if (user?.persona_id && user.photos?.length) ownPhotos.set(user.persona_id, user.photos[0].url);
    },

    get signedIn() {
      return Boolean(this.account.user);
    },

    get passwordHint() {
      return passwordStrength(this.authForm.password);
    },

    get birthdateMax() {
      const limit = new Date();
      limit.setFullYear(limit.getFullYear() - 18);
      return limit.toISOString().slice(0, 10);
    },

    openAuth(screen) {
      this.formError = '';
      this.menuOpen = false;
      this.screen = screen;
    },

    /** Run a form request: spinner flag on, the server's own error text next to the form on failure. */
    async submitForm(task) {
      this.formError = '';
      this.formBusy = true;
      try {
        await task();
      } catch (error) {
        this.formError = error.message;
      } finally {
        this.formBusy = false;
      }
    },

    submitSignup() {
      const f = this.authForm;
      if (!f.acceptTerms || !f.acceptPhotoCheck) {
        this.formError = 'Please tick both boxes to continue.';
        return;
      }
      return this.submitForm(async () => {
        const { user } = await accountRequest('POST', '/api/auth/signup', {
          name: f.name.trim(), email: f.email.trim(), password: f.password, birthdate: f.birthdate,
          accept_terms: f.acceptTerms, accept_photo_check: f.acceptPhotoCheck,
        });
        this.setUser(user);
        Object.assign(this.authForm, { password: '', acceptTerms: false, acceptPhotoCheck: false });
        this.openProfile();
      });
    },

    submitLogin() {
      return this.submitForm(async () => {
        const { user } = await accountRequest('POST', '/api/auth/login', {
          email: this.loginForm.email.trim(), password: this.loginForm.password,
        });
        this.loginForm.password = '';
        this.setUser(user);
        this.screen = 'account';
      });
    },

    async signOut() {
      this.menuOpen = false;
      try {
        await accountRequest('POST', '/api/auth/logout');
      } catch (error) {
        this.showError(`Couldn't sign out: ${error.message}`);
        return;
      }
      this.setUser(null);
      this.profileForm = emptyProfileForm();
      this.companionFor = null;
      this.restart();
      this.showToast('You are signed out.');
    },

    askDeleteAccount() {
      this.menuOpen = false;
      this.formError = '';
      this.deleteOpen = true;
    },

    confirmDeleteAccount() {
      return this.submitForm(async () => {
        await accountRequest('DELETE', '/api/me');
        this.setUser(null);
        this.profileForm = emptyProfileForm();
        this.companionFor = null;
        this.deleteOpen = false;
        this.restart();
        this.showToast('Your account and everything we held about you has been deleted.');
      });
    },

    showToast(text) {
      this.toastText = text;
      clearTimeout(runtime.toast);
      runtime.toast = setTimeout(() => { this.toastText = ''; }, 7000);
    },

    // ---- profile

    async openProfile() {
      this.formError = '';
      this.menuOpen = false;
      this.screen = 'profile';
      const user = this.account.user;
      if (!user?.profile_complete || this.profileForm.headline) return;
      if (user.profile) {               // GET /api/me returns the saved profile: prefill everything
        const saved = user.profile;
        Object.assign(this.profileForm, {
          ...saved, interested_in: [...saved.interested_in], self_traits: [...saved.self_traits],
          values: [...saved.values], interests: [...saved.interests],
          facts: { ...this.profileForm.facts, ...saved.facts }, dealbreakers: [...saved.dealbreakers],
          city: saved.city ?? '', job: saved.job ?? '',
          relationship_goal: saved.relationship_goal ?? 'long_term',
        });
        return;
      }
      // Older server without `profile`: fetch the paper profile so editing doesn't start blank.
      try {
        const view = await runtime.api.getJson(`/api/twin/${encodeURIComponent(user.persona_id)}`);
        const { paper } = view;
        Object.assign(this.profileForm, {
          headline: paper.headline, self_traits: [...paper.self_traits], values: [...paper.values],
          interests: [...paper.interests],
          dealbreakers: FACT_QUESTIONS.filter(q => (view.dealbreakers ?? []).includes(q.label)).map(q => q.key),
        });
      } catch {
        // Not fatal: they can fill the form in again.
      }
    },

    toggleInterested(gender) {
      const list = this.profileForm.interested_in;
      const at = list.indexOf(gender);
      if (at >= 0) list.splice(at, 1);
      else list.push(gender);
    },

    setGoal(value) {
      this.formError = '';
      this.profileForm.relationship_goal = value;
    },

    setFact(key, value) {
      this.formError = '';
      this.profileForm.facts[key] = value;
    },

    toggleDealbreaker(key) {
      const list = this.profileForm.dealbreakers;
      const at = list.indexOf(key);
      if (at >= 0) list.splice(at, 1);
      else list.push(key);
    },

    addChip(field) {
      const text = this.chipDrafts[field].replace(/,/g, ' ').trim().slice(0, MAX_CHIP_CHARS);
      this.chipDrafts[field] = '';
      const list = this.profileForm[field];
      if (!text || list.length >= MAX_CHIPS || list.some(item => item.toLowerCase() === text.toLowerCase())) return;
      list.push(text);
    },

    removeChip(field, index) {
      this.profileForm[field].splice(index, 1);
    },

    saveProfile() {
      const f = this.profileForm;
      for (const field of ['self_traits', 'values', 'interests']) this.addChip(field);   // a half-typed chip counts
      const missing = [];
      if (!f.gender) missing.push('your gender');
      if (!f.interested_in.length) missing.push('who you are interested in');
      if (!f.city.trim() || !f.job.trim()) missing.push('your city and job');
      if (!f.headline.trim()) missing.push('a headline');
      if (!f.relationship_goal) missing.push('what you are looking for');
      if (FORM_FACT_QUESTIONS.some(q => f.facts[q.key] === null)) missing.push('yes or no for all three questions');
      if (missing.length) {
        this.formError = `Please add ${missing.join(', ')}.`;
        return;
      }
      return this.submitForm(async () => {
        const { user } = await accountRequest('PUT', '/api/me/profile', {
          gender: f.gender, interested_in: [...f.interested_in], city: f.city.trim(), job: f.job.trim(),
          headline: f.headline.trim(), self_traits: [...f.self_traits], values: [...f.values],
          interests: [...f.interests], relationship_goal: f.relationship_goal,
          // the server keeps this in step with the goal; short-term is the only "no"
          facts: { ...f.facts, wants_long_term: f.relationship_goal !== 'short_term' },
          dealbreakers: [...f.dealbreakers],
        });
        this.setUser(user);
        this.screen = user.photos.length ? 'account' : 'photos';
      });
    },

    // ---- photos + selfie check

    openPhotos() {
      this.formError = '';
      this.selfieNote = '';
      this.menuOpen = false;
      this.screen = 'photos';
    },

    uploadPhoto(event) {
      const file = event.target.files?.[0];
      event.target.value = '';
      if (!file) return;
      if (this.account.user.photos.length >= MAX_PHOTOS) {
        this.formError = `You can have up to ${MAX_PHOTOS} photos. Remove one first.`;
        return;
      }
      return this.submitForm(async () => {
        const form = new FormData();
        form.append('file', file);
        const photo = await accountRequest('POST', '/api/me/photos', form);
        this.account.user.photos.push(photo);
        this.setUser(this.account.user);
      });
    },

    removePhoto(photo) {
      return this.submitForm(async () => {
        await accountRequest('DELETE', `/api/me/photos/${encodeURIComponent(photo.id)}`);
        this.account.user.photos = this.account.user.photos.filter(p => p.id !== photo.id);
        this.setUser(this.account.user);
      });
    },

    /** The selfie goes to the demo check; the page repeats the server's note word for word. */
    verifySelfie(event) {
      const file = event.target.files?.[0];
      event.target.value = '';
      if (!file) return;
      return this.submitForm(async () => {
        const form = new FormData();
        form.append('file', file);
        const result = await accountRequest('POST', '/api/me/verify', form);
        this.selfieNote = result.note ?? '';
        this.account.user.verification = result.verification;
      });
    },

    get isVerified() {
      return this.account.user?.verification === 'demo_verified';
    },

    // ---- build your twin

    /** Replay mode can't talk to an LLM, so a new account stops at a clear card instead. */
    openBuild() {
      this.menuOpen = false;
      this.formError = '';
      if (!this.account.user?.profile_complete) {
        this.openProfile();
        return;
      }
      if (this.mode !== 'live') {
        this.screen = 'build';
        return;
      }
      const user = this.account.user;
      this.human = { id: user.persona_id, name: user.name, age: user.age, job: this.profileForm.job, city: this.profileForm.city, paper: null };
      if (this.companionFor !== user.persona_id) {
        Object.assign(this, {
          chat: [{ role: 'companion', text: COMPANION_OPENING }], formingTraits: [], formingDealbreakers: [],
          dealbreakers: [], accuracy: 0, companionReady: false, companionDraft: '', companionError: '',
          companionFor: user.persona_id,
        });
      }
      this.screen = 'companion';
    },

    async sendCompanion() {
      const text = this.companionDraft.trim();
      if (!text || this.companionSending) return;
      this.chat.push({ role: 'human', text });
      this.companionDraft = '';
      this.companionError = '';
      this.companionSending = true;
      this.companionTyping = true;
      this.scrollToBottom('[data-scroll="chat"]');
      try {
        const reply = await accountRequest('POST', `/api/companion/${encodeURIComponent(this.human.id)}/chat`, { text });
        this.chat.push({ role: 'companion', text: reply.reply });
        for (const trait of reply.new_traits ?? []) {
          if (!this.formingTraits.some(t => t.name === trait.name)) this.formingTraits.push(trait);
        }
        for (const label of reply.new_dealbreakers ?? []) {
          if (!this.formingDealbreakers.includes(label)) this.formingDealbreakers.push(label);
          this.rememberDealbreaker(label);
        }
        this.accuracy = normalizeAccuracy(reply.accuracy);
        this.companionReady = Boolean(reply.ready);
      } catch (error) {
        this.companionError = error.message;
        this.companionDraft = text;       // hand the message back so nothing is lost
        this.chat.pop();
      } finally {
        this.companionSending = false;
        this.companionTyping = false;
        this.scrollToBottom('[data-scroll="chat"]');
      }
    },

    get humanMessageCount() {
      return this.chat.filter(line => line.role === 'human').length;
    },

    buildMyTwin() {
      return this.submitForm(async () => {
        await accountRequest('POST', `/api/twin/${encodeURIComponent(this.human.id)}/build`);
        await this.goToTwin();
      });
    },

    // ============================================================ utilities

    /**
     * The retry callback lives in `runtime`, not in reactive state: Alpine calls any function an
     * expression evaluates to, so `x-show="notice.retry"` would silently re-run the request.
     */
    showError(text, retry = null) {
      runtime.retry = retry;
      this.notice = { text, canRetry: Boolean(retry) };
    },

    retryNotice() {
      const retry = runtime.retry;
      runtime.retry = null;
      this.notice = null;
      retry?.();
    },

    /** Run a screen-changing request with a spinner; on failure show a friendly retry banner. */
    async withBusy(task, retry) {
      this.busy = true;
      this.notice = null;
      try {
        await task();
      } catch (error) {
        this.showError(error.message, retry);
      } finally {
        this.busy = false;
      }
    },

    scrollToBottom(selector) {
      this.$nextTick(() => {
        const el = document.querySelector(selector);
        if (el) el.scrollTop = el.scrollHeight;
      });
    },
  }));
});
