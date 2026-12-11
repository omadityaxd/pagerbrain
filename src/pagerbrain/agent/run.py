"""Running an investigation: start one, or resume one after a crash, by its thread id."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from pagerbrain.agent.graph import RECURSION_LIMIT, Deps, State, build_graph, initial_state
from pagerbrain.agent.schemas import Alert, Report

OnStep = Callable[[dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class Outcome:
    thread_id: str
    report: Report
    timeline: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    usage: dict[str, float]
    model: str


class Investigator:
    """Runs investigations with durable checkpoints (in memory when none is given)."""

    def __init__(self, deps: Deps, checkpointer: BaseCheckpointSaver[Any] | None = None) -> None:
        self.deps = deps
        self.graph = build_graph(deps, checkpointer or InMemorySaver())

    @staticmethod
    def _config(thread_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}

    def start(
        self, alert: Alert, thread_id: str | None = None, on_step: OnStep | None = None
    ) -> Outcome:
        """Runs a new investigation; `on_step` sees each timeline entry as it happens."""
        thread_id = thread_id or str(uuid.uuid4())
        state = initial_state(alert, self.deps.model.name)
        return self._run(state, thread_id, on_step)

    def resume(self, thread_id: str, on_step: OnStep | None = None) -> Outcome:
        """Continues from the last completed step (a no-op if it had already finished)."""
        if not self.graph.get_state(self._config(thread_id)).values:
            raise LookupError(f"no investigation {thread_id}")
        return self._run(None, thread_id, on_step)

    def _run(self, state: State | None, thread_id: str, on_step: OnStep | None) -> Outcome:
        config = self._config(thread_id)
        # Checkpointed after every step ("sync": written before the next step starts).
        for chunk in self.graph.stream(state, config, stream_mode="updates", durability="sync"):
            for update in chunk.values():
                if on_step is not None and isinstance(update, dict):
                    for entry in update.get("timeline", []):
                        on_step(entry)
        return self._outcome(thread_id, self.graph.get_state(config).values)

    def state(self, thread_id: str) -> State:
        values: State = self.graph.get_state(self._config(thread_id)).values  # type: ignore[assignment]
        return values

    @staticmethod
    def _outcome(thread_id: str, final: dict[str, Any]) -> Outcome:
        return Outcome(
            thread_id=thread_id,
            report=Report.model_validate(final["report"]),
            timeline=final.get("timeline", []),
            evidence=final.get("evidence", []),
            usage=final.get("usage", {}),
            model=final.get("model", "?"),
        )
