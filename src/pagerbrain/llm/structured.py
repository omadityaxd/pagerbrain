"""Asking a model for a JSON object that must match a schema.

The reply is parsed leniently (code fences and text around the object are ignored) and
validated with pydantic. One invalid reply gets one repair attempt that shows the model its
errors; a second failure is an `LlmError`, which the investigation turns into a partial report.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from pydantic import BaseModel, ValidationError

from pagerbrain.llm.base import ChatModel, LlmError, Message, Usage

REPAIR_ATTEMPTS = 1


def extract_json(text: str) -> object:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start : end + 1])


def _problem(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'object'}: {e['msg']}"
            for e in error.errors()[:8]
        )
    return str(error)[:300]


def ask_json[T: BaseModel](
    model: ChatModel,
    messages: Sequence[Message],
    schema: type[T],
    *,
    purpose: str,
    max_tokens: int = 2000,
    deadline: float | None = None,
) -> tuple[T, Usage]:
    """The model's reply as a `schema` instance, and the tokens it cost."""
    conversation = list(messages)
    usage = Usage()
    for attempt in range(REPAIR_ATTEMPTS + 1):
        completion = model.complete(
            conversation, purpose=purpose, max_tokens=max_tokens, deadline=deadline
        )
        usage += Usage.of(completion)
        try:
            return schema.model_validate(extract_json(completion.text)), usage
        except (ValueError, ValidationError) as error:
            if attempt == REPAIR_ATTEMPTS:
                raise LlmError(
                    f"{purpose}: invalid reply after a repair ({_problem(error)})", usage
                ) from None
            conversation += [
                Message(role="assistant", content=completion.text[:4000]),
                Message(
                    role="user",
                    content=f"That reply was not valid: {_problem(error)}. "
                    "Reply again with the corrected JSON object only, as plain text (do not "
                    "call functions: tool calls go in the JSON's action field).",
                ),
            ]
    raise LlmError(f"{purpose}: no valid reply")  # unreachable
