"""Offline tests for app/llm.py: no network, no API key (HTTP is faked with httpx.MockTransport)."""

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from app import llm
from app.llm import (LiveProvider, LLMFormatError, LLMUnavailableError, RateLimiter, Recorder,
                     ReplayMissError, ReplayProvider, clean_reply, describe_schema,
                     extract_json_object, parse_duration, parse_reply)
from app.models import TurnOutput, Verdict

GOOD_TURN = '{"internal_thought": "He is late.", "speech": "Hi, glad you made it.", "vibe_delta": 0.1}'


class Note(BaseModel):      # a schema without `speech`: no fallback is allowed for it
    text: str


# ---------------------------------------------------------------- helpers

class FakeSleep:
    """Records requested sleeps and returns at once, so retry tests take no real time.
    Also serves as the limiter's clock, which moves forward only when something sleeps."""

    def __init__(self):
        self.calls: list[float] = []
        self.now = 0.0

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def chat_response(content: str, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, headers=headers or {},
                          json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def live_provider(replies: list, sleep: FakeSleep | None = None) -> tuple[LiveProvider, list]:
    """A LiveProvider whose HTTP replies are popped from `replies`; returns it and the request log."""
    requests: list[dict] = []
    sleep = sleep or FakeSleep()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else chat_response(reply)

    provider = LiveProvider(api_key="test-key", transport=httpx.MockTransport(handler),
                            limiter=RateLimiter(rpm=60_000, sleep=sleep, clock=sleep.clock),
                            sleep=sleep)
    return provider, requests


def turn_call(provider, call_id: str = "maya-leo/turn-01/maya"):
    return asyncio.run(provider.complete_json(
        call_id=call_id, system="You are Maya's twin.",
        messages=[{"role": "user", "content": "<partner_utterance>Hi!</partner_utterance>"}],
        schema=TurnOutput))


# ---------------------------------------------------------------- parsing

def test_clean_reply_strips_fences_and_think_blocks():
    raw = "<think>plan the answer</think>\nSure!\n```json\n{\"a\": 1}\n```\nHope that helps."
    assert clean_reply(raw) == '{"a": 1}'


def test_extract_json_object_ignores_surrounding_prose_and_braces():
    text = 'I think {this} is it: {"speech": "hi {there}", "n": 2} -- done'
    assert extract_json_object(text) == {"speech": "hi {there}", "n": 2}


def test_extract_json_object_without_object_raises():
    with pytest.raises(ValueError):
        extract_json_object("no json here [1, 2]")


def test_parse_reply_validates_against_schema():
    turn = parse_reply(f"```\n{GOOD_TURN}\n```", TurnOutput)
    assert turn.speech == "Hi, glad you made it." and turn.vibe_delta == 0.1
    with pytest.raises(LLMFormatError) as err:
        parse_reply('{"speech": "hi", "vibe_delta": 5}', TurnOutput)
    assert err.value.raw == '{"speech": "hi", "vibe_delta": 5}'


def test_describe_schema_lists_fields_enums_ranges_and_nested_models():
    turn_hint = describe_schema(TurnOutput)
    assert "- vibe_delta: number from -1 to 1 (optional)" in turn_hint
    assert '"RUDE_TO_STAFF"' in turn_hint and "- speech: string\n" in turn_hint
    verdict_hint = describe_schema(Verdict)
    assert "evidence: list of {turn: integer; speaker: string" in verdict_hint


def test_parse_duration_handles_groq_formats():
    assert parse_duration("14m24s") == 864
    assert parse_duration("4.5s") == 4.5
    assert parse_duration("120ms") == pytest.approx(0.12)
    assert parse_duration("7") == 7
    assert parse_duration(None) is None and parse_duration("soon") is None


# ---------------------------------------------------------------- live provider: JSON path

def test_complete_json_sends_json_mode_and_schema_hint():
    provider, requests = live_provider([GOOD_TURN])
    turn = turn_call(provider)
    assert turn.internal_thought == "He is late."
    body = requests[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == llm.DEFAULT_MODEL
    assert body["messages"][0]["role"] == "system"
    assert "internal_thought: string" in body["messages"][0]["content"]


def test_bad_json_is_retried_once_with_the_validation_error():
    provider, requests = live_provider(['{"speech": "hi", "vibe_delta": 9}', GOOD_TURN])
    turn = turn_call(provider)
    assert turn.speech == "Hi, glad you made it."
    retry_messages = requests[1]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": '{"speech": "hi", "vibe_delta": 9}'}
    assert "vibe_delta" in retry_messages[-1]["content"]


def test_second_failure_falls_back_to_text_as_speech():
    provider, _ = live_provider(["Oh no, they mixed up our order!", "Still just prose, sorry."])
    turn = turn_call(provider)
    assert turn.speech == "Still just prose, sorry."
    assert turn.internal_thought == "" and turn.signal_tags == [] and turn.vibe_delta == 0


def test_fallback_salvages_speech_from_broken_json():
    broken = '{"internal_thought": "ugh", "speech": "Let\'s fix this \\"now\\".", "vibe_delta": 3'
    provider, _ = live_provider([broken, broken])
    assert turn_call(provider).speech == "Let's fix this \"now\"."


def test_schema_without_speech_raises_format_error_after_retry():
    provider, _ = live_provider(["not json", "still not json"])
    with pytest.raises(LLMFormatError) as err:
        asyncio.run(provider.complete_json(call_id="x", system="s", messages=[], schema=Note))
    assert err.value.raw == "still not json"


def test_groq_json_validate_failed_goes_through_the_parse_path():
    rejected = httpx.Response(400, json={"error": {
        "code": "json_validate_failed", "message": "Failed to generate JSON",
        "failed_generation": "I'd rather just talk."}})
    provider, _ = live_provider([rejected, GOOD_TURN])
    assert turn_call(provider).speech == "Hi, glad you made it."


def test_groq_json_validate_failed_without_a_generation_is_retried():
    rejected = httpx.Response(400, json={"error": {
        "code": "json_validate_failed", "message": "Failed to validate JSON."}})
    provider, _ = live_provider([rejected, GOOD_TURN])
    assert turn_call(provider).speech == "Hi, glad you made it."


def test_complete_text_returns_plain_text():
    provider, requests = live_provider(["<think>hmm</think> The rain started at turn 6. "])
    text = asyncio.run(provider.complete_text(call_id="director/turn-06", system="s", messages=[]))
    assert text == "The rain started at turn 6."
    assert "response_format" not in requests[0]


# ---------------------------------------------------------------- live provider: resilience

def test_429_waits_for_retry_after_then_succeeds():
    sleep = FakeSleep()
    limited = httpx.Response(429, headers={"retry-after": "2"}, json={"error": {"message": "slow"}})
    provider, requests = live_provider([limited, GOOD_TURN], sleep)
    assert turn_call(provider).speech == "Hi, glad you made it."
    assert len(requests) == 2
    assert sleep.calls == [2.0]


def test_429_uses_groq_reset_header_when_retry_after_is_missing():
    sleep = FakeSleep()
    limited = httpx.Response(429, headers={"x-ratelimit-reset-tokens": "1.5s"})
    provider, _ = live_provider([limited, GOOD_TURN], sleep)
    turn_call(provider)
    assert sleep.calls == [1.5]


def test_very_long_rate_limit_fails_fast_with_clear_error():
    daily_quota_spent = httpx.Response(429, headers={"retry-after": "3600"})
    provider, requests = live_provider([daily_quota_spent])
    with pytest.raises(LLMUnavailableError, match="rate limited for 3600s"):
        turn_call(provider)
    assert len(requests) == 1


def test_timeouts_are_retried_then_raise_unavailable():
    sleep = FakeSleep()
    timeout = httpx.ReadTimeout("too slow")
    provider, requests = live_provider([timeout, timeout, GOOD_TURN], sleep)
    assert turn_call(provider).speech == "Hi, glad you made it."
    assert sleep.calls == [1.0, 2.0]          # exponential backoff

    provider, _ = live_provider([timeout] * 6, FakeSleep())
    with pytest.raises(LLMUnavailableError, match="gave up after 6 attempts"):
        turn_call(provider)


def test_auth_error_is_not_retried():
    provider, requests = live_provider([httpx.Response(401, json={"error": {"message": "bad key"}})])
    with pytest.raises(LLMUnavailableError, match="HTTP 401: bad key"):
        turn_call(provider)
    assert len(requests) == 1


def test_rate_limiter_spaces_requests():
    sleep = FakeSleep()
    limiter = RateLimiter(rpm=60, sleep=sleep, clock=sleep.clock)   # one request per second

    async def three_requests():
        for _ in range(3):
            async with limiter.slot():
                pass

    asyncio.run(three_requests())
    assert sleep.calls == [1.0, 1.0]


# ---------------------------------------------------------------- record + replay

def test_recorder_to_replay_round_trip(tmp_path):
    provider, _ = live_provider(["not json at all", GOOD_TURN, "  Rain! "])
    recorder = Recorder(provider)
    live_turn = turn_call(recorder, "maya-leo/turn-01/maya")
    asyncio.run(recorder.complete_text(call_id="maya-leo/director/turn-06", system="s", messages=[]))
    path = recorder.save(tmp_path / "maya.json")

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["maya-leo/turn-01/maya"] == "not json at all"            # raw, not parsed
    assert "maya-leo/turn-01/maya#retry" in saved

    replay = ReplayProvider.load(path)
    assert turn_call(replay, "maya-leo/turn-01/maya") == live_turn
    text = asyncio.run(replay.complete_text(call_id="maya-leo/director/turn-06", system="s",
                                            messages=[]))
    assert text == "Rain!"


def test_recorder_save_merges_with_existing_file(tmp_path):
    path = tmp_path / "maya.json"
    path.write_text(json.dumps({"maya-leo/b1/turn-04/leo": "old branch"}), encoding="utf-8")
    recorder = Recorder(ReplayProvider({"maya-leo/b2/turn-04/leo": GOOD_TURN}))
    turn_call(recorder, "maya-leo/b2/turn-04/leo")
    recorder.save(path)
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {
        "maya-leo/b1/turn-04/leo", "maya-leo/b2/turn-04/leo"}


def test_replay_load_merges_a_folder(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"x": GOOD_TURN}), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"y": GOOD_TURN}), encoding="utf-8")
    assert set(ReplayProvider.load(tmp_path).recordings) == {"x", "y"}
    assert ReplayProvider.load(tmp_path / "missing").recordings == {}


def test_replay_miss_names_the_call_id_and_close_matches():
    replay = ReplayProvider({"maya-leo/turn-03/maya": GOOD_TURN})
    with pytest.raises(ReplayMissError) as err:
        turn_call(replay, "maya-leo/turn-03/leo")
    assert "maya-leo/turn-03/leo" in str(err.value)
    assert "Closest recorded: maya-leo/turn-03/maya" in str(err.value)

    with pytest.raises(ReplayMissError, match="no recordings are loaded"):
        turn_call(ReplayProvider({}), "anything")


# ---------------------------------------------------------------- choosing a provider

@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    """Point get_llm at an empty .env so the developer's real key never leaks into a test."""
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / ".env")
    for name in ("GROQ_API_KEY", "MODE", "LLM_BASE_URL", "LLM_MODEL", "LLM_RPM"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_get_llm_uses_replay_without_a_key(isolated_env):
    isolated_env.setenv("MODE", "live")
    assert isinstance(llm.get_llm(), ReplayProvider)


def test_get_llm_uses_replay_by_default_even_with_a_key(isolated_env):
    isolated_env.setenv("GROQ_API_KEY", "test-key")
    assert isinstance(llm.get_llm(), ReplayProvider)


def test_get_llm_uses_live_with_mode_and_key(isolated_env):
    isolated_env.setenv("MODE", "live")
    isolated_env.setenv("GROQ_API_KEY", "test-key")
    isolated_env.setenv("LLM_MODEL", "some/model")
    provider = llm.get_llm()
    assert isinstance(provider, LiveProvider) and provider.model == "some/model"


# ---------------------------------------------------------------- recording branches + replay fallback

def test_recorder_reuses_earlier_replies_without_calling_the_model():
    class Exploding(llm.BaseProvider):
        mode = "live"

        async def _raw_completion(self, *args, **kwargs):
            raise AssertionError("the model must not be called for a reused call_id")

    recorder = Recorder(Exploding(), reuse={"a-b/turn-01/a": '{"internal_thought": "t", "speech": "hi"}'})
    out = asyncio.run(recorder.complete_json(call_id="a-b/turn-01/a", system="s", messages=[],
                                             schema=TurnOutput))
    assert out.speech == "hi"
    assert "a-b/turn-01/a" in recorder.recording        # saved again with the new branch


def test_replay_follows_a_recorded_branch_when_the_chosen_one_is_missing():
    recorded = {"a-b/b0/turn-03/a": '{"internal_thought": "t", "speech": "branch zero"}'}
    replay = ReplayProvider(recorded)
    out = asyncio.run(replay.complete_json(call_id="a-b/b2/turn-03/a", system="s", messages=[],
                                           schema=TurnOutput))
    assert out.speech == "branch zero"


def test_replay_still_misses_calls_outside_any_branch():
    replay = ReplayProvider({"a-b/b0/turn-03/a": "{}"})
    with pytest.raises(ReplayMissError):
        asyncio.run(replay.complete_json(call_id="a-b/turn-01/a", system="s", messages=[],
                                         schema=TurnOutput))


def reply(speech: str) -> str:
    return json.dumps({"internal_thought": "t", "speech": speech})


def replay_speech(replay: ReplayProvider, call_id: str) -> str:
    return asyncio.run(replay.complete_json(call_id=call_id, system="s", messages=[],
                                            schema=TurnOutput)).speech


def test_replay_falls_back_to_the_longest_common_prefix_of_answers():
    """Recorded paths 000 and 210; a judge on 21x must stay on 210, one on 1xx on 000."""
    recorded = {}
    for path in ("000", "210"):
        recorded[f"a-b/b{path[0]}/turn-03/a"] = reply(f"c1 {path}")
        recorded[f"a-b/b{path[:2]}/turn-07/a"] = reply(f"c2 {path}")
        recorded[f"a-b/b{path}/turn-13/a"] = reply(f"c3 {path}")
        recorded[f"a-b/b{path}/vote/a"] = json.dumps({"yes": True, "reason": path})
    replay = ReplayProvider(recorded)

    assert replay_speech(replay, "a-b/b2/turn-03/a") == "c1 210"         # exact
    assert replay_speech(replay, "a-b/b21/turn-07/a") == "c2 210"        # exact
    assert replay_speech(replay, "a-b/b212/turn-13/a") == "c3 210"       # prefix "21"
    assert replay_speech(replay, "a-b/b22/turn-07/a") == "c2 210"        # prefix "2"
    assert replay_speech(replay, "a-b/b1/turn-03/a") == "c1 000"         # tie: lowest segment
    assert replay_speech(replay, "a-b/b12/turn-07/a") == "c2 000"        # stays on that path
    assert replay_speech(replay, "a-b/b122/turn-13/a") == "c3 000"
    vote = asyncio.run(replay.complete_json(call_id="a-b/b211/vote/a", system="s", messages=[],
                                            schema=VoteLike))
    assert vote.reason == "210"


class VoteLike(BaseModel):
    yes: bool
    reason: str


def test_replay_fallback_never_crosses_pairs_or_turns():
    replay = ReplayProvider({"a-b/b000/turn-13/a": reply("ab"), "a-c/b111/turn-15/a": reply("ac")})
    with pytest.raises(ReplayMissError):
        replay_speech(replay, "a-c/b000/turn-13/a")
    with pytest.raises(ReplayMissError):
        replay_speech(replay, "a-b/b000/turn-15/a")
