"""The tool interface and the toolbox that runs tools safely.

A tool declares its arguments as a Pydantic model (which becomes the JSON schema the model
sees) and returns plain text. Everything else is the toolbox's job, so no tool can skip it:

  validate arguments -> run -> catch failures -> redact -> cap the size -> record evidence

A failing tool never raises into the investigation: its error becomes evidence too ("storage
answered 403" is exactly what an investigation needs to know).
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from pagerbrain.tools.evidence import Evidence, EvidenceLedger
from pagerbrain.tools.redact import redact

DEFAULT_MAX_CHARS = 6000


class ToolError(Exception):
    """An expected failure, safe to show the model as-is (e.g. a refused query)."""


class Tool[ArgsT: BaseModel](ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    args_model: type[ArgsT]
    # False: the answer can't change during an investigation, so a repeat is never useful.
    live: ClassVar[bool] = True

    @abstractmethod
    def run(self, args: ArgsT) -> str:
        """Returns the result as text, or raises ToolError."""

    def schema(self) -> dict[str, Any]:
        """The function-calling schema: name, description, JSON schema of the arguments."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.args_model.model_json_schema(),
        }


def cap(text: str, max_chars: int) -> tuple[str, bool]:
    """Trims `text` to `max_chars`, saying how much was cut."""
    if len(text) <= max_chars:
        return text, False
    cut = len(text) - max_chars
    return f"{text[:max_chars]}\n[truncated: {cut} more characters]", True


def _validation_message(error: ValidationError) -> str:
    problems = [
        f"{'.'.join(str(p) for p in item['loc']) or 'arguments'}: {item['msg']}"
        for item in error.errors()
    ]
    return "invalid arguments: " + "; ".join(problems)


class Toolbox:
    """The tools of one investigation, recording every call in its evidence ledger."""

    def __init__(
        self,
        tools: Sequence[Tool[Any]],
        ledger: EvidenceLedger | None = None,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        self._tools = {tool.name: tool for tool in tools}
        if len(self._tools) != len(tools):
            raise ValueError("tool names must be unique")
        self.ledger = ledger if ledger is not None else EvidenceLedger()
        self.max_chars = max_chars

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def call(self, name: str, raw_args: Mapping[str, object] | None = None) -> Evidence:
        started = time.monotonic()
        args_record: dict[str, Any] = dict(raw_args or {})
        tool = self._tools.get(name)
        if tool is None:
            ok, text = False, f"unknown tool {name!r}; available: {', '.join(self._tools)}"
        else:
            try:
                # Models send "" or null for arguments they don't mean to set.
                given = {k: v for k, v in (raw_args or {}).items() if v not in ("", None)}
                args = tool.args_model.model_validate(given)
                args_record = args.model_dump(mode="json")
                ok, text = True, tool.run(args)
            except ValidationError as error:
                ok, text = False, _validation_message(error)
            except ToolError as error:
                ok, text = False, str(error)
            except Exception as error:  # a tool bug must not end the investigation
                ok, text = False, f"tool error ({type(error).__name__}): {error}"
        content, truncated = cap(redact(text), self.max_chars)
        safe_args = json.loads(redact(json.dumps(args_record, default=str)))
        return self.ledger.record(
            tool=name,
            args=safe_args,
            ok=ok,
            content=content,
            truncated=truncated,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
