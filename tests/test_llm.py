from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import BaseModel

from pagerbrain.config import LlmProvider, Settings
from pagerbrain.llm import build_chat_model
from pagerbrain.llm.base import Completion, LlmError, Message, Usage
from pagerbrain.llm.http import (
    AnthropicModel,
    OpenAICompatibleModel,
    parse_body_wait,
    parse_wait,
    post_json,
)
from pagerbrain.llm.offline import OfflineModel
from pagerbrain.llm.structured import ask_json, extract_json

KEY = "gsk_" + "k" * 40
MESSAGES = [Message(role="system", content="be brief"), Message(role="user", content="hi")]


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def openai_reply(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        },
    )


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "7"}, 7.0),
        ({"x-ratelimit-reset-tokens": "2.272s"}, 2.272),
        ({"x-ratelimit-reset-tokens": "1m26.4s"}, 86.4),
        ({"x-ratelimit-reset-requests": "1h2m3s"}, 3723.0),
        ({"x-ratelimit-reset-tokens": "250ms"}, None),
        ({}, None),
    ],
)
def test_wait_times_come_from_the_provider_headers(
    headers: dict[str, str], expected: float | None
) -> None:
    assert parse_wait(headers) == expected


def test_openai_compatible_sends_json_mode_and_reads_usage() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return openai_reply('{"ok": true}')

    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1/",
        model="m",
        api_key=KEY,
        client=client(handle),
    )

    completion = model.complete(MESSAGES, purpose="triage", max_tokens=99)

    assert completion == Completion('{"ok": true}', 12, 3)
    assert model.name == "groq/m"
    assert str(seen[0].url) == "https://api.test/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(seen[0].content)
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_completion_tokens"] == 99
    assert body["messages"][0] == {"role": "system", "content": "be brief"}


def test_rate_limits_are_waited_out() -> None:
    replies = iter(
        [
            httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "slow"}}),
            httpx.Response(503, text="busy"),
            openai_reply("{}"),
        ]
    )
    waits: list[float] = []
    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1",
        model="m",
        api_key=KEY,
        client=client(lambda _r: next(replies)),
        sleep=waits.append,
    )

    assert model.complete(MESSAGES, purpose="x").text == "{}"
    assert waits == [3.25, 4.25]


def test_a_rate_limit_that_never_ends_gives_up() -> None:
    waits: list[float] = []
    always = client(lambda _r: httpx.Response(429, headers={"retry-after": "60"}))

    with pytest.raises(LlmError, match="still rate-limited"):
        post_json(always, "https://api.test", {}, {}, provider="groq", sleep=waits.append)
    assert sum(waits) <= 250


def test_client_errors_fail_at_once_without_the_key() -> None:
    bad = client(lambda _r: httpx.Response(401, json={"error": {"message": "invalid api key"}}))
    model = OpenAICompatibleModel(
        provider="groq", base_url="https://api.test/v1", model="m", api_key=KEY, client=bad
    )

    with pytest.raises(LlmError, match="groq error 401: invalid api key") as raised:
        model.complete(MESSAGES, purpose="x")
    assert KEY not in str(raised.value)


def test_an_unreachable_provider_is_an_llm_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LlmError, match="unreachable: ConnectError"):
        post_json(
            client(refuse), "https://api.test", {}, {}, provider="ollama", sleep=lambda _s: None
        )


def test_a_reply_without_a_message_is_an_llm_error() -> None:
    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1",
        model="m",
        api_key=KEY,
        client=client(lambda _r: httpx.Response(200, json={"choices": []})),
    )

    with pytest.raises(LlmError, match="no message"):
        model.complete(MESSAGES, purpose="x")


def test_anthropic_moves_the_system_prompt_and_joins_text_blocks() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": '{"a":'}, {"type": "text", "text": "1}"}],
                "usage": {"input_tokens": 20, "output_tokens": 4},
            },
        )

    model = AnthropicModel(model="claude-x", api_key="sk-ant-" + "a" * 30, client=client(handle))

    assert model.complete(MESSAGES, purpose="x") == Completion('{"a":1}', 20, 4)
    body = json.loads(seen[0].content)
    assert body["system"] == "be brief"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert seen[0].headers["anthropic-version"] == "2023-06-01"


# --- Structured replies ---------------------------------------------------------------------


class Answer(BaseModel):
    value: int


class Replies:
    name = "replies/test"

    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)
        self.prompts: list[list[Message]] = []

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        self.prompts.append(list(messages))
        return Completion(self.texts.pop(0), 10, 2)


@pytest.mark.parametrize(
    "text",
    [
        '{"value": 3}',
        '```json\n{"value": 3}\n```',
        'Sure! Here it is: {"value": 3} Hope that helps.',
    ],
)
def test_json_is_found_in_the_reply(text: str) -> None:
    assert extract_json(text) == {"value": 3}


def test_an_invalid_reply_is_repaired_once() -> None:
    model = Replies('{"value": "three"}', '{"value": 3}')

    answer, usage = ask_json(model, MESSAGES, Answer, purpose="t")

    assert answer == Answer(value=3)
    assert usage == Usage(calls=2, input_tokens=20, output_tokens=4)
    assert "value: Input should be a valid integer" in model.prompts[1][-1].content


def test_two_invalid_replies_are_an_error() -> None:
    with pytest.raises(LlmError, match="invalid reply after a repair"):
        ask_json(Replies("nope", "still nope"), MESSAGES, Answer, purpose="t")


def test_usage_adds_up() -> None:
    total = Usage.of(Completion("", 5, 1)) + Usage.of(Completion("", 7, 2))

    assert total == Usage(2, 12, 3)
    assert total.total_tokens == 15


# --- Choosing a provider --------------------------------------------------------------------


def test_providers_are_a_configuration_change(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(llm_provider="groq", groq_api_key=KEY)

    assert build_chat_model(settings).name == "groq/openai/gpt-oss-120b"
    assert build_chat_model(settings, LlmProvider.OLLAMA).name == "ollama/qwen3:8b"
    assert isinstance(build_chat_model(settings, LlmProvider.FAKE), OfflineModel)
    pinned = make_settings(llm_provider="gemini", gemini_api_key="AIza" + "x" * 35, llm_model="g-1")
    assert build_chat_model(pinned).name == "gemini/g-1"
    claude = make_settings(anthropic_api_key="sk-ant-" + "a" * 30)
    assert build_chat_model(claude, LlmProvider.ANTHROPIC).name == "anthropic/claude-sonnet-5-5"


def test_a_missing_key_is_reported(make_settings: Callable[..., Settings]) -> None:
    with pytest.raises(LlmError, match="GROQ_API_KEY"):
        build_chat_model(make_settings(llm_provider="groq"))


def test_a_reply_the_provider_rejected_comes_back_for_repair() -> None:
    rejected = httpx.Response(
        400,
        json={
            "error": {
                "message": "Failed to generate JSON.",
                "code": "json_validate_failed",
                "failed_generation": '{"value": 3,,}',
            }
        },
    )
    replies = iter([rejected, openai_reply('{"value": 3}')])
    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1",
        model="m",
        api_key=KEY,
        client=client(lambda _r: next(replies)),
    )

    answer, usage = ask_json(model, MESSAGES, Answer, purpose="t")

    assert answer == Answer(value=3)
    assert usage.calls == 2
    assert usage.input_tokens > 12  # the rejected call's tokens are estimated, not lost


def test_a_native_tool_call_is_repaired_into_json() -> None:
    rejected = httpx.Response(
        400,
        json={
            "error": {
                "message": "Tool choice is none, but model called a tool",
                "code": "tool_use_failed",
                "failed_generation": '{"name": "logs", "arguments": {}}',
            }
        },
    )
    replies = iter([rejected, openai_reply('{"value": 5}')])
    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1",
        model="m",
        api_key=KEY,
        client=client(lambda _r: next(replies)),
    )
    seen: list[list[Message]] = []
    original = model.complete

    def spy(
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        seen.append(list(messages))
        return original(messages, purpose=purpose, max_tokens=max_tokens, deadline=deadline)

    model.complete = spy  # type: ignore[method-assign]

    answer, _ = ask_json(model, MESSAGES, Answer, purpose="t")

    assert answer == Answer(value=5)
    assert "do not call functions" in seen[1][-1].content


def test_a_call_never_runs_past_its_deadline() -> None:
    now = [100.0]
    slow = client(lambda _r: httpx.Response(429, headers={"retry-after": "30"}))

    with pytest.raises(LlmError, match="would pass the time budget"):
        post_json(
            slow,
            "https://api.test",
            {},
            {},
            provider="groq",
            sleep=lambda _s: None,
            deadline=120.0,
            clock=lambda: now[0],
        )
    with pytest.raises(LlmError, match="out of time"):
        post_json(
            slow, "https://api.test", {}, {}, provider="groq", deadline=102.0, clock=lambda: now[0]
        )


def test_request_timeouts_shrink_to_fit_the_deadline() -> None:
    timeouts: list[object] = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        return openai_reply("{}")

    post_json(
        client(handle),
        "https://api.test",
        {},
        {},
        provider="groq",
        deadline=130.0,
        clock=lambda: 100.0,
    )

    assert timeouts == [30.0]


def test_reasoning_effort_is_sent_only_when_set() -> None:
    bodies: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return openai_reply('{"ok": true}')

    for effort in (None, "low"):
        OpenAICompatibleModel(
            provider="groq",
            base_url="https://api.test/v1",
            model="m",
            api_key=KEY,
            client=client(handle),
            reasoning_effort=effort,
        ).complete(MESSAGES, purpose="triage")
    assert "reasoning_effort" not in bodies[0]
    assert bodies[1]["reasoning_effort"] == "low"


def test_a_long_wait_the_server_asks_for_is_kept_in_the_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "3600"}, json={"error": "tpd"})

    model = OpenAICompatibleModel(
        provider="groq",
        base_url="https://api.test/v1",
        model="m",
        api_key=KEY,
        client=client(handle),
        sleep=lambda _: None,
    )
    with pytest.raises(LlmError, match="server asked to wait 3600 s"):
        model.complete(MESSAGES, purpose="triage")


def gemini_429(quota_id: str, delay: str) -> list[dict[str, object]]:
    """The shape Gemini's OpenAI-compatible endpoint really answers with (2026-12-14)."""
    return [
        {
            "error": {
                "code": 429,
                "message": "You exceeded your current quota",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.Help", "links": []},
                    {"violations": [{"quotaId": quota_id, "quotaValue": "15"}]},
                    {"retryDelay": delay},
                ],
            }
        }
    ]


def test_gemini_waits_come_from_the_body() -> None:
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)  # 23:00 the day before, Pacific
    minute = gemini_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "57s")[0]
    day = gemini_429("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "12s")[0]
    assert parse_body_wait(minute, now) == 57.0
    assert parse_body_wait(day, now) == 3600.0
    for other in (None, {}, {"error": "tpd"}, {"error": {"details": ["x"]}}):
        assert parse_body_wait(other, now) is None


def test_a_gemini_minute_limit_is_waited_out_and_a_daily_one_fails_at_once() -> None:
    waits: list[float] = []
    minute = gemini_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "57s")
    replies = [httpx.Response(429, json=minute), openai_reply("{}")]
    post_json(
        client(lambda _r: replies.pop(0)),
        "https://api.test",
        {},
        {},
        provider="gemini",
        sleep=waits.append,
    )
    assert waits == [57.25]

    calls: list[httpx.Request] = []

    def spent(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "3600"}, json=[{"error": {}}])

    with pytest.raises(LlmError, match=r"rate-limited.*asked to wait 3600 s"):
        post_json(client(spent), "https://api.test", {}, {}, provider="gemini", sleep=waits.append)
    assert len(calls) == 1
