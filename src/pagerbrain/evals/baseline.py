"""The baseline: one model call with the alert and the last N log lines. No tools, no loop.

It answers "does the agent's investigation add anything over pasting the logs into a chat?".
It gets the same system prompt (the same knowledge of Reelplane) and must write the same
report, citing the log lines as evidence E1, so the same grader applies.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pagerbrain.agent import prompts
from pagerbrain.agent.schemas import Alert, Report
from pagerbrain.llm.base import ChatModel, LlmError, Message, Usage
from pagerbrain.llm.structured import ask_json
from pagerbrain.tools.base import Tool, Toolbox
from pagerbrain.tools.evidence import Evidence, EvidenceLedger

LOG_LINES = 50
LOG_CHARS = 8000
REPORT_TOKENS = 3000


@dataclass
class BaselineResult:
    report: Report | None
    evidence: Evidence
    usage: Usage
    seconds: float
    error: str | None = None


def baseline_messages(alert: Alert, logs: Evidence, now: str) -> list[Message]:
    return [
        Message(role="system", content=prompts.BASELINE_SYSTEM),
        Message(
            role="user",
            content=(
                f"Now: {now}\n{prompts.render_alert(alert)}\n\n"
                f"The last {LOG_LINES} log lines (all services, newest first):\n{logs.render()}"
                "\n\nYou have no tools: this is everything you get. Write the incident report. "
                "Every claim cites E1 (the only evidence). Use verdict root_cause only if the "
                "logs support a cause; all_clear only if they show the system healthy; "
                "otherwise abstain. Reply as:\n" + prompts.REPORT_SHAPE
            ),
        ),
    ]


def run_baseline(
    model: ChatModel, tools: Sequence[Tool[Any]], alert: Alert, *, now: str
) -> BaselineResult:
    box = Toolbox(tools, EvidenceLedger(), max_chars=LOG_CHARS)
    logs = box.call("logs", {"limit": LOG_LINES, "minutes": 120})
    started = time.monotonic()
    try:
        report, usage = ask_json(
            model,
            baseline_messages(alert, logs, now),
            Report,
            purpose="baseline",
            max_tokens=REPORT_TOKENS,
        )
    except LlmError as error:
        return BaselineResult(
            None, logs, error.usage or Usage(), time.monotonic() - started, str(error)
        )
    return BaselineResult(report, logs, usage, time.monotonic() - started)
