"""Providers over plain HTTPS, no SDKs.

Groq, Gemini and Ollama all serve the OpenAI-compatible chat completions API, so one client
covers the three; Anthropic has its own small Messages API. Both clients retry rate limits
(429) and server errors, waiting as long as the provider asks (Retry-After or the rate-limit
reset headers) within a bounded total, then give up with `LlmError`. Keys travel only in
headers and never appear in errors.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pagerbrain.llm.base import Completion, LlmError, Message

REQUEST_TIMEOUT_S = 120.0
MAX_ATTEMPTS = 6
MAX_WAIT_S = 65.0
MAX_TOTAL_WAIT_S = 240.0
MIN_REQUEST_S = 5.0
_RETRYABLE = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
# Groq answers 400 with the model's reply attached when JSON mode rejects it, or when the
# model tried to call a function natively instead of writing JSON.
_REJECTED_CODES = frozenset({"json_validate_failed", "tool_use_failed"})
_DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?$")

Sleep = Callable[[float], None]
log = logging.getLogger("pagerbrain.llm")


class RejectedOutputError(LlmError):
    """The provider refused the model's own reply (Groq: invalid JSON, or a native function
    call). Carries the reply, so it can be repaired like any bad reply."""

    def __init__(self, provider: str, generation: str) -> None:
        super().__init__(f"{provider} rejected the model's reply as invalid JSON")
        self.generation = generation


def _rejected_generation(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except ValueError, AttributeError:
        return None
    if isinstance(error, dict) and error.get("code") in _REJECTED_CODES:
        return str(error.get("failed_generation") or "")
    return None


def parse_wait(headers: Mapping[str, str]) -> float | None:
    """Seconds to wait before retrying, from Retry-After or a token-limit reset header."""
    retry_after = headers.get("retry-after")
    if retry_after:
        try:
            return float(retry_after)
        except ValueError:
            pass
    for name in ("x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        value = headers.get(name, "").strip()
        match = _DURATION.match(value) if value else None
        if match and any(match.groups()):
            hours, minutes, seconds = (float(g) if g else 0.0 for g in match.groups())
            return hours * 3600 + minutes * 60 + seconds
    return None


def _error_body(response: httpx.Response) -> object:
    """The JSON error body, or None. Gemini's OpenAI endpoint wraps its errors in a list."""
    try:
        body = response.json()
    except ValueError:
        return None
    return body[0] if isinstance(body, list) and body else body


def _until_gemini_daily_reset(now: datetime) -> float:
    """Gemini's requests-per-day quotas reset at midnight Pacific time."""
    local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), local.tzinfo)
    return (midnight.astimezone(UTC) - now).total_seconds()


def parse_body_wait(body: object, now: datetime) -> float | None:
    """Seconds to wait from a Gemini 429 body: it sends no rate-limit headers. For a daily
    quota, the time until the reset (its own retryDelay there can be only seconds)."""
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    wait: float | None = None
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict):
            continue
        for violation in detail.get("violations") or []:
            if "PerDay" in str(violation.get("quotaId", "")):
                return _until_gemini_daily_reset(now)
        match = _DURATION.match(str(detail.get("retryDelay", "")))
        if match and match.group(3):
            wait = float(match.group(3))
    return wait


def _error_detail(response: httpx.Response) -> str:
    body = _error_body(response)
    if body is None:
        return response.text[:300]
    error = body.get("error", body) if isinstance(body, dict) else body
    message = error.get("message", error) if isinstance(error, dict) else error
    return str(message)[:300]


def post_json(
    client: httpx.Client,
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    *,
    provider: str,
    sleep: Sleep = time.sleep,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """POSTs `body`, retrying what is worth retrying; returns the JSON response.

    Never runs past `deadline` (a time.monotonic() value): request timeouts shrink to fit and a
    wait that would cross it ends the call with LlmError instead."""
    waited = 0.0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        remaining = None if deadline is None else deadline - clock()
        if remaining is not None and remaining < MIN_REQUEST_S:
            raise LlmError(f"{provider}: out of time (the investigation's time budget)")
        timeout = REQUEST_TIMEOUT_S if remaining is None else min(REQUEST_TIMEOUT_S, remaining)
        try:
            response = client.post(url, headers=dict(headers), json=dict(body), timeout=timeout)
        except httpx.TransportError as error:
            if attempt == MAX_ATTEMPTS:
                raise LlmError(f"{provider} unreachable: {type(error).__name__}") from None
            wait = min(2.0**attempt, MAX_WAIT_S)
            reason = type(error).__name__
        else:
            if response.is_success:
                data = response.json()
                if not isinstance(data, dict):
                    raise LlmError(f"{provider} returned unexpected JSON")
                return data
            generation = _rejected_generation(response) if response.status_code == 400 else None
            if generation is not None:
                raise RejectedOutputError(provider, generation)
            if response.status_code not in _RETRYABLE or attempt == MAX_ATTEMPTS:
                raise LlmError(
                    f"{provider} error {response.status_code}: {_error_detail(response)}"
                )
            asked = parse_wait(response.headers) or parse_body_wait(
                _error_body(response), datetime.now(UTC)
            )
            wait = min(asked or 2.0**attempt, MAX_WAIT_S)
            reason = f"HTTP {response.status_code}"
            if asked:
                # Unclamped, so a caller can tell a per-minute limit from a daily one.
                reason += f" (server asked to wait {asked:.0f} s)"
            if asked and asked > MAX_TOTAL_WAIT_S:
                # A daily quota: retrying sooner only spends more of it.
                raise LlmError(f"{provider} still rate-limited (last: {reason})")
        if waited + wait > MAX_TOTAL_WAIT_S:
            raise LlmError(
                f"{provider} still rate-limited or failing after {waited:.0f} s (last: {reason})"
            )
        if deadline is not None and clock() + wait + MIN_REQUEST_S > deadline:
            raise LlmError(
                f"{provider}: {reason}, and waiting {wait:.0f} s would pass the time budget"
            )
        log.warning("%s: %s; retrying in %.1f s (attempt %d)", provider, reason, wait, attempt)
        sleep(wait + 0.25)
        waited += wait
    raise LlmError(f"{provider}: no answer")  # unreachable: the loop returns or raises


class OpenAICompatibleModel:
    """Groq, Gemini (its OpenAI-compatible endpoint) and Ollama."""

    def __init__(
        self,
        *,
        provider: str,
        base_url: str,
        model: str,
        api_key: str | None,
        client: httpx.Client | None = None,
        sleep: Sleep = time.sleep,
        reasoning_effort: str | None = None,
    ) -> None:
        self._provider = provider
        self._reasoning_effort = reasoning_effort
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(timeout=REQUEST_TIMEOUT_S)
        self._sleep = sleep

    @property
    def name(self) -> str:
        return f"{self._provider}/{self._model}"

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [m.model_dump() for m in messages],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": max_tokens,
            "temperature": 0.2,
        }
        if self._reasoning_effort:
            # Reasoning models (gpt-oss, Gemini 2.5+): fewer hidden reasoning tokens when lower.
            body["reasoning_effort"] = self._reasoning_effort
        try:
            data = post_json(
                self._client,
                self._url,
                self._headers,
                body,
                provider=self._provider,
                sleep=self._sleep,
                deadline=deadline,
            )
        except RejectedOutputError as rejected:
            # Tokens were spent but not reported: estimate them (~4 characters a token).
            prompt_chars = sum(len(m.content) for m in messages)
            return Completion(rejected.generation, prompt_chars // 4, len(rejected.generation) // 4)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except KeyError, IndexError, TypeError:
            raise LlmError(f"{self._provider} returned no message") from None
        usage = data.get("usage") or {}
        return Completion(
            text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        )


class AnthropicModel:
    """Claude, through the Messages API."""

    URL = "https://api.anthropic.com/v1/messages"
    VERSION = "2023-06-01"

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        client: httpx.Client | None = None,
        sleep: Sleep = time.sleep,
    ) -> None:
        self._model = model
        self._headers = {"x-api-key": api_key, "anthropic-version": self.VERSION}
        self._client = client or httpx.Client(timeout=REQUEST_TIMEOUT_S)
        self._sleep = sleep

    @property
    def name(self) -> str:
        return f"anthropic/{self._model}"

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        body = {
            "model": self._model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [m.model_dump() for m in messages if m.role != "system"],
        }
        data = post_json(
            self._client,
            self.URL,
            self._headers,
            body,
            provider="anthropic",
            sleep=self._sleep,
            deadline=deadline,
        )
        text = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        usage = data.get("usage") or {}
        return Completion(
            text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
        )
