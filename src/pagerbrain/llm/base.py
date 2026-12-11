"""One small interface for every model provider.

All model calls in Pagerbrain go through `ChatModel.complete`: a list of messages in, text and
token counts out. Providers differ only in how they are reached (see http.py), so switching
between Gemini, Groq, Claude and a local Ollama model is a configuration change.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

Role = Literal["system", "user", "assistant"]


class LlmError(Exception):
    """The model could not answer usefully (unreachable, rate-limited too long, bad output).

    `usage`: tokens already spent on the failed attempt (they still count against budgets)."""

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class Usage:
    """Token counts, added up across calls."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.calls + other.calls,
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
        )

    @staticmethod
    def of(completion: Completion) -> Usage:
        return Usage(1, completion.input_tokens, completion.output_tokens)


class ChatModel(Protocol):
    @property
    def name(self) -> str:
        """`provider/model`, recorded with every investigation."""
        ...

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        """One chat completion asking for a JSON object. `purpose` names the step (e.g.
        "triage"): providers ignore it, the offline model answers by it. `deadline`
        (time.monotonic()): give up with LlmError rather than run past it."""
        ...
