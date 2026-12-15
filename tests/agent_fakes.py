"""A scripted model and fake tools, for deterministic graph tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, ClassVar

from pydantic import BaseModel

from pagerbrain.llm.base import Completion, LlmError, Message
from pagerbrain.tools.base import Tool, ToolError


class SimulatedCrash(BaseException):
    """Like the process dying: not an Exception, so nothing in the graph catches it."""


Reply = dict[str, object] | str | Exception


class ScriptedModel:
    """Replies per step from a script; records every call (purpose and prompt)."""

    name = "scripted/test"

    def __init__(self, script: dict[str, list[Reply]]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, list[Message]]] = []

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        self.calls.append((purpose, list(messages)))
        queue = self.script.get(purpose)
        if not queue:
            raise LlmError(f"script has no reply left for {purpose}")
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, BaseException):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return Completion(text, 1000, 100)

    def purposes(self) -> list[str]:
        return [p for p, _ in self.calls]


class NoArgs(BaseModel):
    pass


class QueryArgs(BaseModel):
    q: str = ""


class FakeHealth(Tool[NoArgs]):
    name: ClassVar[str] = "health"
    description: ClassVar[str] = "Health snapshot."
    args_model = NoArgs

    def run(self, args: NoArgs) -> str:
        return "worker_seen_age_s: 912 (stale)\nqueued_jobs: 40"


class FakeDocs(Tool[QueryArgs]):
    name: ClassVar[str] = "docs"
    description: ClassVar[str] = "Docs search."
    args_model = QueryArgs

    def run(self, args: QueryArgs) -> str:
        return "[runbooks/jobs-and-worker.md#symptoms] A stale heartbeat means the worker is down."


class FakeLogs(Tool[QueryArgs]):
    name: ClassVar[str] = "logs"
    description: ClassVar[str] = "Log search."
    args_model = QueryArgs

    def __init__(self, crash_on: int | None = None, fail: bool = False) -> None:
        self.calls = 0
        self.crash_on = crash_on
        self.fail = fail

    def run(self, args: QueryArgs) -> str:
        self.calls += 1
        if self.crash_on is not None and self.calls == self.crash_on:
            raise SimulatedCrash
        if self.fail:
            raise ToolError("database unreachable: timeout")
        return f"logs for {args.q!r}: worker exited at 14:02 (OOM killed); ops@example.com"


def tools(logs: FakeLogs | None = None) -> list[Tool[Any]]:
    return [FakeHealth(), FakeDocs(), logs or FakeLogs()]


# --- Canned replies -------------------------------------------------------------------------

TRIAGE: dict[str, object] = {
    "symptom": "videos stuck in processing",
    "blast_radius": "processing",
    "started_at": "2026-12-11T14:02:00Z",
    "severity": "high",
    "notes": "E1 shows a stale heartbeat",
}


def hypothesis(
    hid: str, status: str = "open", rank: int = 1, evidence: list[str] | None = None
) -> dict[str, object]:
    causes = {"H1": ("worker down", "worker", "worker"), "H2": ("queue stuck", "queue", "queue")}
    cause, category, component = causes.get(hid, ("other", "unknown", "unknown"))
    angles = {"H1": "dependency", "H2": "config_change"}
    return {
        "id": hid,
        "cause": cause,
        "category": category,
        "component": component,
        "angle": angles.get(hid, "other"),
        "status": status,
        "rank": rank,
        "evidence": evidence or [],
    }


HYPOTHESES: dict[str, object] = {"hypotheses": [hypothesis("H1"), hypothesis("H2", rank=2)]}


def decide_action(q: str, notes: dict[str, str] | None = None) -> dict[str, object]:
    return {
        "notes": notes or {"E1": "heartbeat stale", "E2": "runbook: worker down"},
        "hypotheses": [hypothesis("H1"), hypothesis("H2", rank=2)],
        "thought": f"check logs for {q}",
        "action": {"tool": "logs", "args": {"q": q}, "purpose": f"look for {q}"},
        "conclude": False,
    }


def decide_conclude(notes: dict[str, str] | None = None) -> dict[str, object]:
    return {
        "notes": notes or {"E3": "worker OOM-killed at 14:02"},
        "hypotheses": [
            hypothesis("H1", "supported", 1, ["E1", "E3"]),
            hypothesis("H2", "ruled_out", 2, ["E3"]),
        ],
        "thought": "the worker died; conclude",
        "action": None,
        "conclude": True,
    }


def verify_plan(q: str = "restarts") -> dict[str, object]:
    return {
        "hypothesis": "H1",
        "contradiction": "the worker heartbeating after 14:02",
        "action": {"tool": "logs", "args": {"q": q}, "purpose": "try to disprove H1"},
    }


def verdict(contradicts: bool, eid: str = "E4") -> dict[str, object]:
    return {"notes": {eid: "no restart since"}, "contradicts": contradicts, "explanation": "x"}


def report(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "verdict": "root_cause",
        "summary": {"text": "The worker was OOM-killed at 14:02.", "evidence": ["E3"]},
        "impact": {"text": "Jobs queue up; videos stay processing.", "evidence": ["E1"]},
        "started_at": {"text": "14:02, the last heartbeat", "evidence": ["E1", "E3"]},
        "root_cause": {
            "category": "worker",
            "component": "worker",
            "description": {"text": "Worker out of memory", "evidence": ["E3"]},
        },
        "causal_chain": [{"text": "OOM kill -> no heartbeat -> queue grows", "evidence": ["E3"]}],
        "evidence": [{"id": "E3", "why": "the kill"}, {"id": "E1", "why": "stale heartbeat"}],
        "ruled_out": [{"text": "H2: the queue drains when a worker runs", "evidence": ["E3"]}],
        "confidence": 0.8,
        "suggested_fix": "Raise the worker's memory limit and restart it.",
        "if_fix_fails": "Check FFmpeg memory use per job.",
    }
    return {**base, **overrides}


def happy_script() -> dict[str, list[Reply]]:
    return {
        "triage": [TRIAGE],
        "hypothesize": [HYPOTHESES],
        "decide": [decide_action("worker exit"), decide_conclude()],
        "verify": [verify_plan()],
        "verify_judge": [verdict(contradicts=False)],
        "report": [report()],
    }
