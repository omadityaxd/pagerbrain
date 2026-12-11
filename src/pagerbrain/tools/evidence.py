"""Evidence: every tool call's result, with an id the report must cite.

The ledger hands out short sequential ids (`E1`, `E2`, ...) per investigation: easy for a model
to copy exactly, and easy for the citation validator (Phase 4) to check. `render()` wraps the
content in delimiters the content itself can't close, so text inside a tool result (a video
title, a log line) can't pose as the end of the data or as new instructions.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_TAG = re.compile(r"<(/?)(evidence)", re.I)


class Evidence(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^E\d+$")
    tool: str
    args: dict[str, Any]
    ok: bool
    content: str
    truncated: bool = False
    duration_ms: int = Field(ge=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    def render(self) -> str:
        """The result as the model sees it: delimited, attributed, and marked as data."""
        body = _TAG.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", self.content)
        status = "ok" if self.ok else "error"
        truncated = ' truncated="true"' if self.truncated else ""
        return (
            f'<evidence id="{self.id}" tool="{self.tool}" status="{status}"{truncated}>\n'
            f"{body}\n"
            "</evidence>"
        )


class EvidenceLedger:
    """The evidence gathered in one investigation, in order."""

    def __init__(self, items: Iterable[Evidence] = ()) -> None:
        """`items`: evidence already gathered (an investigation resumed from a checkpoint)."""
        self._items: dict[str, Evidence] = {item.id: item for item in items}

    def record(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        ok: bool,
        content: str,
        truncated: bool,
        duration_ms: int,
    ) -> Evidence:
        evidence = Evidence(
            id=f"E{len(self._items) + 1}",
            tool=tool,
            args=args,
            ok=ok,
            content=content,
            truncated=truncated,
            duration_ms=duration_ms,
        )
        self._items[evidence.id] = evidence
        return evidence

    def get(self, evidence_id: str) -> Evidence | None:
        return self._items.get(evidence_id)

    def __contains__(self, evidence_id: object) -> bool:
        return evidence_id in self._items

    def __len__(self) -> int:
        return len(self._items)

    def all(self) -> list[Evidence]:
        return list(self._items.values())
