"""Budgets: hard limits per investigation, and a daily token cap across all of them.

Per investigation: tool calls, model tokens, and active time (summed per step, so a crash
and a resume don't count the downtime). Running out never crashes an investigation: when tool
calls run out the model writes its report from what it has; when tokens, time or the daily
cap run out, a partial report is assembled without the model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol

import psycopg


@dataclass(frozen=True, slots=True)
class Budget:
    max_tool_calls: int = 12
    max_tokens: int = 90_000
    max_seconds: float = 900.0
    daily_tokens: int = 600_000
    max_verify_rounds: int = 2
    max_gap_rounds: int = 2
    max_report_attempts: int = 3
    max_consecutive_tool_failures: int = 3


class DailyUsage(Protocol):
    def used_today(self) -> int: ...

    def add(self, tokens: int) -> None: ...


def _today() -> date:
    return datetime.now(UTC).date()


class MemoryDailyUsage:
    """For tests and for runs without the agent's database."""

    def __init__(self, used: int = 0) -> None:
        self._day = _today()
        self._used = used

    def used_today(self) -> int:
        if self._day != _today():
            self._day, self._used = _today(), 0
        return self._used

    def add(self, tokens: int) -> None:
        self._used = self.used_today() + tokens


class PostgresDailyUsage:
    """Tokens per UTC day in `pagerbrain.llm_usage`, shared by every investigation."""

    def __init__(self, conn: psycopg.Connection[object]) -> None:
        self._conn = conn

    def used_today(self) -> int:
        row = self._conn.execute(
            "select tokens from pagerbrain.llm_usage where day = %s", [_today()]
        ).fetchone()
        return int(row[0]) if row else 0  # type: ignore[index]

    def add(self, tokens: int) -> None:
        self._conn.execute(
            "insert into pagerbrain.llm_usage as u (day, tokens) values (%s, %s)"
            " on conflict (day) do update set tokens = u.tokens + excluded.tokens",
            [_today(), tokens],
        )
