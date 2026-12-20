"""LLM layer: one interface, three providers.

- LiveProvider   talks to any OpenAI-compatible endpoint (Groq free tier by default).
- Recorder       wraps a provider and keeps every raw reply, so a live run can be saved.
- ReplayProvider answers from saved recordings, so the app runs with no API key.

Every call carries a deterministic `call_id` such as "maya-leo/turn-03/maya" so a live run can be
recorded and replayed exactly. After each steering checkpoint the orchestrator adds the human's
chip to a branch segment: "maya-leo/b1/turn-04/leo", then "maya-leo/b12/turn-08/leo", then
"maya-leo/b120/turn-14/leo".

Providers only differ in how they fetch a *raw* reply string (`_raw_completion`). Parsing,
validation, the retry-on-bad-JSON and the fallback live in `BaseProvider`, so a recorded reply is
turned into exactly the same object in replay as it was live.
"""

import asyncio
import difflib
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Awaitable, Callable, Protocol, TypeVar

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
RECORDINGS_DIR = ROOT / "data" / "recordings"

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
# Chosen on 19 Dec from Groq's free-tier list: best in-character role-play of the candidates
# (gpt-oss-120b, gpt-oss-20b), JSON mode works, no hidden reasoning tokens eating the budget,
# ~0.6 s per call. Free tier per model: 100 requests/day, 8000 tokens/minute.
DEFAULT_MODEL = "qwen/qwen3.8-27b"
DEFAULT_RPM = 20
DEFAULT_TEMPERATURE = 0.7
MAX_TOKENS = 1024

RETRY_SUFFIX = "#retry"        # call_id of the second attempt after a malformed reply


class LLMError(Exception):
    """Base class for everything this module raises."""


class LLMFormatError(LLMError):
    """The model's reply could not be turned into the requested schema, even after a retry."""

    def __init__(self, message: str, raw: str):
        super().__init__(message)
        self.raw = raw


class LLMUnavailableError(LLMError):
    """The endpoint could not be reached or kept refusing (rate limit, auth, outage)."""


class ReplayMissError(LLMError):
    """Replay mode was asked for a call that was never recorded."""


class LLM(Protocol):
    async def complete_json(self, *, call_id: str, system: str, messages: list[dict],
                            schema: type[T], temperature: float | None = None) -> T:
        """Return the reply parsed into `schema`. Never raises on bad model JSON: retries,
        then falls back (see implementation notes)."""
        ...

    async def complete_text(self, *, call_id: str, system: str, messages: list[dict],
                            temperature: float | None = None) -> str:
        ...


# ---------------------------------------------------------------- parsing (shared by all modes)

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)
_CODE_FENCE = re.compile(r"```[a-zA-Z]*\s*(.*?)```", re.DOTALL)
_SPEECH_FIELD = re.compile(r'"speech"\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)


def clean_reply(raw: str) -> str:
    """Drop reasoning blocks and markdown fences that some models wrap around their answer."""
    text = _THINK_BLOCK.sub("", raw or "")
    fenced = _CODE_FENCE.search(text)
    if fenced:
        text = fenced.group(1)
    return text.strip()


def extract_json_object(text: str) -> dict:
    """Return the first JSON object in `text`, ignoring any prose around it."""
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("no JSON object found in the reply")


def parse_reply(raw: str, schema: type[T]) -> T:
    """Raw model text -> validated schema instance. Raises LLMFormatError with a short reason."""
    try:
        return schema.model_validate(extract_json_object(clean_reply(raw)))
    except (ValueError, ValidationError) as exc:   # ValidationError is a ValueError, listed for clarity
        raise LLMFormatError(_short_error(exc), raw) from exc


def fallback_reply(raw: str, schema: type[T]) -> T | None:
    """Last resort for schemas with a `speech` field: keep the date moving with what the model said.

    Required text fields become "" and everything else takes its default. Returns None when the
    schema has no `speech` field or cannot be built from defaults.
    """
    if "speech" not in schema.model_fields:
        return None
    speech = _salvage_speech(raw)
    if not speech:
        return None
    values: dict = {name: "" for name, field in schema.model_fields.items()
                    if field.is_required() and field.annotation is str}
    values["speech"] = speech
    try:
        return schema.model_validate(values)
    except ValidationError:
        return None


def _salvage_speech(raw: str) -> str:
    """Prefer the `speech` value from half-broken JSON; otherwise use the cleaned text itself."""
    text = clean_reply(raw)
    match = _SPEECH_FIELD.search(text)
    if match:
        try:
            return json.loads(f'"{match.group(1)}"').strip()
        except json.JSONDecodeError:
            return match.group(1).strip()
    return text


def _short_error(exc: Exception, limit: int = 600) -> str:
    return str(exc).replace("\n", " ")[:limit]


@cache
def describe_schema(schema: type[BaseModel]) -> str:
    """A compact field list appended to the system prompt, e.g. `- vibe_delta: number from -1 to 1`.

    JSON mode guarantees *some* JSON; this tells the model *which* JSON, in far fewer tokens
    than the raw JSON Schema (tokens per minute are the scarce resource on the free tier).
    """
    spec = schema.model_json_schema()
    lines = ["Reply with ONE JSON object and nothing else. Fields:"]
    lines += _describe_fields(spec, spec.get("$defs", {}), indent="- ")
    return "\n".join(lines)


def _describe_fields(spec: dict, defs: dict, indent: str) -> list[str]:
    required = set(spec.get("required", []))
    lines = []
    for name, prop in spec.get("properties", {}).items():
        optional = "" if name in required else " (optional)"
        lines.append(f"{indent}{name}: {_describe_type(prop, defs)}{optional}")
    return lines


def _describe_type(prop: dict, defs: dict) -> str:
    if "$ref" in prop:
        nested = defs[prop["$ref"].split("/")[-1]]
        fields = "; ".join(line.strip() for line in _describe_fields(nested, defs, indent=""))
        return "{" + fields + "}"
    if "enum" in prop:
        return "one of " + ", ".join(json.dumps(v) for v in prop["enum"])
    if "anyOf" in prop:
        return " or ".join(_describe_type(option, defs) for option in prop["anyOf"])
    kind = prop.get("type", "any")
    if kind == "array":
        return "list of " + _describe_type(prop.get("items", {}), defs)
    if kind in ("number", "integer") and ("minimum" in prop or "maximum" in prop):
        return f"{kind} from {prop.get('minimum', '-inf')} to {prop.get('maximum', 'inf')}"
    return kind


# ---------------------------------------------------------------- the shared JSON/text logic

class BaseProvider:
    """Implements the LLM protocol on top of `_raw_completion`, which subclasses provide."""

    mode = "base"

    async def _raw_completion(self, call_id: str, system: str, messages: list[dict], *,
                              temperature: float, json_mode: bool) -> str:
        raise NotImplementedError

    async def complete_json(self, *, call_id: str, system: str, messages: list[dict],
                            schema: type[T], temperature: float = DEFAULT_TEMPERATURE) -> T:
        system = f"{system}\n\n{describe_schema(schema)}"
        raw = await self._raw_completion(call_id, system, messages,
                                         temperature=temperature, json_mode=True)
        try:
            return parse_reply(raw, schema)
        except LLMFormatError as first:
            log.warning("bad JSON for %s (%s); retrying once", call_id, first)
            retry_messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"That reply was invalid: {first}. "
                                            "Answer again with only the corrected JSON object."},
            ]
            raw = await self._raw_completion(call_id + RETRY_SUFFIX, system, retry_messages,
                                             temperature=temperature, json_mode=True)
        try:
            return parse_reply(raw, schema)
        except LLMFormatError as second:
            fallback = fallback_reply(raw, schema)
            if fallback is None:
                raise
            log.warning("bad JSON again for %s (%s); using the text as speech", call_id, second)
            return fallback

    async def complete_text(self, *, call_id: str, system: str, messages: list[dict],
                            temperature: float = DEFAULT_TEMPERATURE) -> str:
        raw = await self._raw_completion(call_id, system, messages,
                                         temperature=temperature, json_mode=False)
        return _THINK_BLOCK.sub("", raw).strip()


# ---------------------------------------------------------------- live provider + rate limiting

Sleep = Callable[[float], Awaitable[None]]


class RateLimiter:
    """Spaces requests evenly (requests per minute) and caps how many are in flight.

    One instance is shared by every LiveProvider in the process, because the free-tier quota is
    per API key, not per date: two concurrent dates must queue behind the same budget.
    """

    def __init__(self, rpm: int, max_concurrency: int = 4, *, sleep: Sleep = asyncio.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._interval = 60.0 / max(rpm, 1)
        self._next_slot = 0.0
        self._sleep = sleep
        self._clock = clock
        self._lock = asyncio.Lock()
        self._in_flight = asyncio.Semaphore(max_concurrency)

    @asynccontextmanager
    async def slot(self):
        async with self._in_flight:
            async with self._lock:          # waiters queue in order behind the lock
                wait = self._next_slot - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                self._next_slot = max(self._clock(), self._next_slot) + self._interval
            yield

    def hold_off(self, seconds: float) -> None:
        """Delay *every* caller's next request, e.g. after a 429 or when the token budget is low."""
        self._next_slot = max(self._next_slot, self._clock() + seconds)


@cache
def _shared_limiter(rpm: int) -> RateLimiter:
    return RateLimiter(rpm)


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_DURATION_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}


def parse_duration(value: str | None) -> float | None:
    """'14m24s' / '4.48s' / '120ms' / '7' (seconds) -> seconds. None if absent or unreadable."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    parts = _DURATION_PART.findall(value)
    if not parts:
        return None
    return sum(float(number) * _DURATION_SECONDS[unit] for number, unit in parts)


def retry_delay(headers: httpx.Headers) -> float | None:
    """How long the server asked us to wait, from `retry-after` or Groq's reset headers."""
    for name in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        seconds = parse_duration(headers.get(name))
        if seconds is not None:
            return seconds
    return None


class LiveProvider(BaseProvider):
    """Any OpenAI-compatible chat endpoint. 429s and timeouts make calls slower, never crash them,
    until the retries run out; then LLMUnavailableError says why."""

    mode = "live"
    LOW_TOKEN_BUDGET = 1500   # below this many tokens left in the minute, pause before the next call

    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL, model: str = DEFAULT_MODEL,
                 *, rpm: int = DEFAULT_RPM, limiter: RateLimiter | None = None,
                 max_retries: int = 5, max_wait_s: float = 90, timeout_s: float = 60,
                 transport: httpx.AsyncBaseTransport | None = None, sleep: Sleep = asyncio.sleep):
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self._limiter = limiter or _shared_limiter(rpm)
        self._max_retries = max_retries
        self._max_wait_s = max_wait_s
        self._timeout_s = timeout_s
        self._transport = transport
        self._sleep = sleep

    async def _raw_completion(self, call_id: str, system: str, messages: list[dict], *,
                              temperature: float, json_mode: bool) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": temperature,
            "max_tokens": MAX_TOKENS,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        problem = "no attempt made"
        for attempt in range(self._max_retries + 1):
            try:
                async with self._limiter.slot():
                    response = await self._post(body)
            except httpx.TransportError as exc:       # timeouts, resets, DNS
                problem = f"network error: {exc!r}"
                await self._sleep(_backoff(attempt))
                continue

            if response.status_code == 429 or response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                self._wait_before_retry(response, attempt, call_id)
                continue
            if response.status_code >= 400:
                return self._failed_generation_or_raise(response)
            self._respect_token_budget(response.headers)
            return response.json()["choices"][0]["message"].get("content") or ""

        raise LLMUnavailableError(f"{call_id}: gave up after {self._max_retries + 1} attempts "
                                  f"({problem})")

    async def _post(self, body: dict) -> httpx.Response:
        async with httpx.AsyncClient(transport=self._transport, timeout=self._timeout_s) as client:
            return await client.post(self._url, json=body,
                                     headers={"Authorization": f"Bearer {self._api_key}"})

    def _wait_before_retry(self, response: httpx.Response, attempt: int, call_id: str) -> None:
        delay = retry_delay(response.headers) or _backoff(attempt)
        if delay > self._max_wait_s:
            # e.g. the daily request quota is spent: waiting minutes would just look like a hang.
            raise LLMUnavailableError(f"{call_id}: rate limited for {delay:.0f}s "
                                      f"(HTTP {response.status_code}); try again later")
        log.info("HTTP %s on %s; waiting %.1fs", response.status_code, call_id, delay)
        self._limiter.hold_off(delay)

    def _failed_generation_or_raise(self, response: httpx.Response) -> str:
        error = _error_body(response)
        # Groq rejects JSON-mode output that is not valid JSON but returns what the model wrote:
        # hand that to the normal parse/retry/fallback path instead of failing the call. Live on
        # gpt-oss-20b the rejection sometimes carries no generation at all; an empty reply still
        # earns the one retry, rather than ending the whole date on a single bad sample.
        if error.get("code") == "json_validate_failed":
            return error.get("failed_generation") or ""
        raise LLMUnavailableError(f"HTTP {response.status_code}: "
                                  f"{error.get('message') or response.text[:300]}")

    def _respect_token_budget(self, headers: httpx.Headers) -> None:
        remaining = headers.get("x-ratelimit-remaining-tokens")
        if remaining and remaining.isdigit() and int(remaining) < self.LOW_TOKEN_BUDGET:
            self._limiter.hold_off(parse_duration(headers.get("x-ratelimit-reset-tokens")) or 5)


def _backoff(attempt: int) -> float:
    return min(2.0 ** attempt, 30.0)


def _error_body(response: httpx.Response) -> dict:
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        return {}
    return error if isinstance(error, dict) else {"message": str(error)}


# ---------------------------------------------------------------- record + replay

class Recorder(BaseProvider):
    """Wraps a provider and keeps `call_id -> raw reply`. Raw, not parsed: replay then goes
    through the very same parsing code, so it cannot drift from what happened live."""

    def __init__(self, inner: BaseProvider, reuse: dict[str, str] | None = None):
        """`reuse`: replies recorded earlier. Those calls are answered from it instead of the
        model, so a new relay branch continues the *same* first turns it was recorded with (and
        costs no quota for them), and a run cut short by the daily limit can resume later."""
        self.inner = inner
        self.mode = inner.mode
        self.reuse = dict(reuse or {})
        self.recording: dict[str, str] = {}

    async def _raw_completion(self, call_id: str, system: str, messages: list[dict], *,
                              temperature: float, json_mode: bool) -> str:
        if call_id in self.reuse:
            raw = self.reuse[call_id]
        else:
            raw = await self.inner._raw_completion(call_id, system, messages,
                                                   temperature=temperature, json_mode=json_mode)
        self.recording[call_id] = raw
        return raw

    def save(self, path: Path | str) -> Path:
        """Write to `path` (e.g. RECORDINGS_DIR / "maya.json"), merged into what is already there:
        relay branches are recorded in separate runs but belong in one file."""
        path = Path(path)
        merged = _read_recording(path) if path.exists() else {}
        merged.update(self.recording)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                        encoding="utf-8")
        return path


class ReplayProvider(BaseProvider):
    """Serves recorded raw replies by call_id. Needs no key and no network."""

    mode = "replay"

    def __init__(self, recordings: dict[str, str]):
        self.recordings = recordings
        # (pair, call suffix) -> every branch segment recorded for it, e.g. ("maya-leo",
        # "turn-08/leo") -> ["00", "12"]. Built once: the fallback looks here on every miss.
        self._branches: dict[tuple[str, str], list[str]] = {}
        for call_id in recordings:
            match = _BRANCHED.match(call_id)
            if match:
                key = (match["pair"], match["rest"])
                self._branches.setdefault(key, []).append(match["seg"])

    @classmethod
    def load(cls, source: Path | str = RECORDINGS_DIR) -> "ReplayProvider":
        """Load one recording file, or merge every *.json in a folder (missing folder = empty)."""
        source = Path(source)
        if source.is_dir():
            files = sorted(source.glob("*.json"))
        else:
            files = [source] if source.exists() else []
        recordings: dict[str, str] = {}
        for file in files:
            recordings.update(_read_recording(file))
        return cls(recordings)

    async def _raw_completion(self, call_id: str, system: str, messages: list[dict], *,
                              temperature: float, json_mode: bool) -> str:
        for candidate in self._branch_candidates(call_id):
            if candidate in self.recordings:
                return self.recordings[candidate]
        raise ReplayMissError(self._miss_message(call_id))

    def _branch_candidates(self, call_id: str) -> list[str]:
        """The call itself, then the same call on the recorded branch closest to it.

        A judge may pick answers whose path was never recorded (the free tier limits how many
        we can record). The date then follows the recorded path that shares the longest prefix
        of answers with theirs (ties: the lowest segment), rather than stopping. Every call
        of a date ranks the same way, and paths are saved complete, so once the date has left
        the judge's path it stays on one coherent recorded path.
        """
        match = _BRANCHED.match(call_id)
        if not match:
            return [call_id]
        wanted, pair, rest = match["seg"], match["pair"], match["rest"]
        recorded = self._branches.get((pair, rest), [])
        ranked = sorted(recorded, key=lambda seg: (-_common_prefix(seg, wanted),
                                                   abs(len(seg) - len(wanted)), seg))
        return [call_id] + [f"{pair}/b{seg}/{rest}" for seg in ranked if seg != wanted]

    def _miss_message(self, call_id: str) -> str:
        if not self.recordings:
            return (f"no recording for call_id '{call_id}': no recordings are loaded "
                    f"(expected JSON files in {RECORDINGS_DIR}). Set MODE=live with a key "
                    "or record a run with scripts/record.py.")
        close = difflib.get_close_matches(call_id, self.recordings, n=3)
        hint = f" Closest recorded: {', '.join(close)}." if close else ""
        return (f"no recording for call_id '{call_id}' ({len(self.recordings)} calls loaded)."
                f"{hint}")


# "<pair>/b<digits>/<rest>", e.g. "dev-clara/b220/vote/dev" -> pair, seg "220", rest "vote/dev".
_BRANCHED = re.compile(r"^(?P<pair>[^/]+)/b(?P<seg>\d+)/(?P<rest>.+)$")


def _common_prefix(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def _read_recording(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must hold a JSON object of call_id -> raw reply")
    return data


# ---------------------------------------------------------------- choosing a provider

def get_llm() -> LLM:
    """Live provider if MODE=live and a key is set; otherwise the replay provider."""
    load_dotenv(ENV_FILE)              # real environment variables win over the file
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if os.getenv("MODE", "replay").strip().lower() == "live" and api_key:
        return LiveProvider(
            api_key=api_key,
            base_url=os.getenv("LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL,
            model=os.getenv("LLM_MODEL", "").strip() or DEFAULT_MODEL,
            rpm=int(os.getenv("LLM_RPM", "").strip() or DEFAULT_RPM),
        )
    return ReplayProvider.load()
