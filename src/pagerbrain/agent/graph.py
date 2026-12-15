"""The investigation graph: triage → hypothesize → evidence loop → verify → report.

    triage ──► hypothesize ──► decide ◄──────────┐
                                 │  ▲            │
                         action  ▼  │ evidence   │ contradiction found
                                act ─────► verify_judge
                                 ▲               │ holds up
                    conclude ──► verify ─────────┤
                                                 ▼
                                    report ──► END   (partial ──► END on hard stops)

- triage: an automatic health snapshot, then the model classifies the symptom.
- hypothesize: an automatic docs search, then 2 to 4 ranked causes, each with a test.
- decide/act: the model notes what the newest evidence shows, re-ranks the hypotheses and
  picks the next tool call (no repeat within seconds), until it concludes or the tool budget
  is spent. Concluding needs competing causes tested; if not, it is sent back (bounded).
- verify: before concluding, one tool call aimed at disproving the leading hypothesis. If it
  does, back to decide (bounded rounds).
- report: a fresh health snapshot if the last is old, then a structured report, rejected and
  regenerated (bounded) until the citation validator accepts it; a fallback abstain otherwise.
- partial: when tokens, time, the daily cap or the model run out, or tools keep failing, a
  report of what is known is assembled without the model. Never a crash, never a hang.

State is plain JSON (dicts, lists, strings), checkpointed after every step, so an
investigation resumes after a crash from its last completed step. Evidence lives in the state,
and the ledger is rebuilt from it, so ids continue where they left off.
"""

from __future__ import annotations

import operator
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, NotRequired, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, ValidationError

from pagerbrain.agent import prompts
from pagerbrain.agent.budget import Budget, DailyUsage, MemoryDailyUsage
from pagerbrain.agent.schemas import (
    Action,
    Alert,
    Claim,
    Decision,
    Hypotheses,
    Hypothesis,
    Report,
    Triage,
    VerifyPlan,
    VerifyVerdict,
)
from pagerbrain.agent.validator import validate_report
from pagerbrain.llm.base import ChatModel, LlmError, Message, Usage
from pagerbrain.llm.structured import ask_json
from pagerbrain.tools.base import Tool, Toolbox
from pagerbrain.tools.evidence import Evidence, EvidenceLedger

RECURSION_LIMIT = 120
# A live check repeated sooner than this would show the same thing.
REPEAT_WINDOW_S = 15.0
MIN_TESTED = 2
REQUIRED_ANGLES = {
    "config_change": "that a setting or limit changed (the config tool shows what is in force)",
    "dependency": "that something this part relies on failed or changed",
}


@dataclass(frozen=True)
class TokenProfile:
    """How much of each tool result and note the model sees again (the main token levers)."""

    name: str
    tool_output_chars: int
    note_chars: int
    docs_top_k: int


# Phase 4's settings, kept to measure the reduction against.
PHASE4 = TokenProfile("phase4", tool_output_chars=4000, note_chars=300, docs_top_k=4)
COMPACT = TokenProfile("compact", tool_output_chars=2000, note_chars=160, docs_top_k=3)
PROFILES = {p.name: p for p in (PHASE4, COMPACT)}


def _merge(left: dict[str, str], right: dict[str, str]) -> dict[str, str]:
    return {**left, **right}


class State(TypedDict):
    alert: dict[str, Any]
    model: NotRequired[str]
    triage: NotRequired[dict[str, Any] | None]
    hypotheses: NotRequired[list[dict[str, Any]]]
    evidence: Annotated[list[dict[str, Any]], operator.add]
    notes: Annotated[dict[str, str], _merge]
    timeline: Annotated[list[dict[str, Any]], operator.add]
    usage: NotRequired[dict[str, float]]
    route: NotRequired[str]
    pending: NotRequired[dict[str, Any] | None]
    hint: NotRequired[str]
    verify_rounds: NotRequired[int]
    gap_rounds: NotRequired[int]
    tool_failures: NotRequired[int]
    stop_reason: NotRequired[str | None]
    report: NotRequired[dict[str, Any] | None]


def initial_state(alert: Alert, model_name: str) -> State:
    return State(
        alert=alert.model_dump(mode="json"),
        model=model_name,
        evidence=[],
        notes={},
        timeline=[],
        usage=empty_usage(),
    )


def empty_usage() -> dict[str, float]:
    return {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "seconds": 0}


class Stop(Exception):  # noqa: N818 - a signal, not an error
    """A hard stop: the investigation ends with a partial report."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Deps:
    model: ChatModel
    tools: Sequence[Tool[Any]]
    budget: Budget = field(default_factory=Budget)
    daily: DailyUsage = field(default_factory=MemoryDailyUsage)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    profile: TokenProfile = COMPACT


# --- One step's bookkeeping -----------------------------------------------------------------


class Step:
    """What one node did: model calls, tool calls, timeline entries. Turned into the node's
    state update by `finish`."""

    def __init__(self, deps: Deps, state: State, node: str) -> None:
        self.deps = deps
        self.state = state
        self.node = node
        self.usage = Usage()
        self.tool_calls = 0
        self.evidence: list[Evidence] = []
        self.timeline: list[dict[str, Any]] = []
        self.started = time.monotonic()

    # State, as typed objects
    @property
    def alert(self) -> Alert:
        return Alert.model_validate(self.state["alert"])

    @property
    def triage(self) -> Triage | None:
        raw = self.state.get("triage")
        return Triage.model_validate(raw) if raw else None

    @property
    def hypotheses(self) -> list[Hypothesis]:
        return [Hypothesis.model_validate(h) for h in self.state.get("hypotheses", [])]

    @property
    def all_evidence(self) -> list[Evidence]:
        return [Evidence.model_validate(e) for e in self.state["evidence"]] + self.evidence

    @property
    def notes(self) -> dict[str, str]:
        return dict(self.state.get("notes", {}))

    @property
    def elapsed(self) -> float:
        """Active seconds: earlier steps plus this one so far."""
        base = (self.state.get("usage") or empty_usage())["seconds"]
        return base + time.monotonic() - self.started

    def total(self, key: str) -> float:
        base = self.state.get("usage") or empty_usage()
        extra = {
            "llm_calls": self.usage.calls,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "tool_calls": self.tool_calls,
        }
        return base.get(key, 0) + extra.get(key, 0)

    @property
    def tool_calls_left(self) -> int:
        return int(self.deps.budget.max_tool_calls - self.total("tool_calls"))

    def log(self, kind: str, summary: str, **extra: object) -> None:
        entry = {"at": self.deps.clock().isoformat(), "node": self.node, "kind": kind}
        self.timeline.append({**entry, "summary": summary[:600], **extra})

    # Doing things
    def check_budget(self) -> None:
        budget = self.deps.budget
        tokens = self.total("input_tokens") + self.total("output_tokens")
        if tokens >= budget.max_tokens:
            raise Stop(f"token budget used up ({int(tokens)} of {budget.max_tokens})")
        if self.elapsed >= budget.max_seconds:
            raise Stop(f"time budget used up ({budget.max_seconds:.0f} s)")
        if self.deps.daily.used_today() >= budget.daily_tokens:
            raise Stop(f"daily token cap reached ({budget.daily_tokens})")

    def ask[T: BaseModel](self, messages: list[Message], schema: type[T], purpose: str) -> T:
        self.check_budget()
        try:
            deadline = time.monotonic() + self.deps.budget.max_seconds - self.elapsed
            result, usage = ask_json(
                self.deps.model, messages, schema, purpose=purpose, deadline=deadline
            )
        except LlmError as error:
            if error.usage is not None:
                self.usage += error.usage
                self.deps.daily.add(error.usage.total_tokens)
            raise Stop(f"model error: {error}") from None
        self.usage += usage
        self.deps.daily.add(usage.total_tokens)
        self.log(
            "llm",
            purpose,
            tokens=usage.total_tokens,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )
        return result

    def call_tool(self, action: Action) -> Evidence:
        ledger = EvidenceLedger(self.all_evidence)
        box = Toolbox(self.deps.tools, ledger, max_chars=self.deps.profile.tool_output_chars)
        evidence = box.call(action.tool, action.args)
        self.tool_calls += 1
        self.evidence.append(evidence)
        first_line = evidence.content.strip().splitlines()[0] if evidence.content.strip() else ""
        self.log(
            "tool",
            action.purpose or action.tool,
            tool=action.tool,
            args=evidence.args,
            evidence_id=evidence.id,
            ok=evidence.ok,
            result=first_line[:200],
        )
        return evidence

    def finish(self, updates: dict[str, Any], seconds: float) -> dict[str, Any]:
        usage = dict(self.state.get("usage") or empty_usage())
        usage["llm_calls"] += self.usage.calls
        usage["input_tokens"] += self.usage.input_tokens
        usage["output_tokens"] += self.usage.output_tokens
        usage["tool_calls"] += self.tool_calls
        usage["seconds"] = round(usage["seconds"] + seconds, 3)
        return {
            **updates,
            "usage": usage,
            "evidence": [e.model_dump(mode="json") for e in self.evidence],
            "timeline": self.timeline,
        }


# --- The nodes ------------------------------------------------------------------------------


def _unique(hypotheses: Sequence[Hypothesis]) -> list[dict[str, Any]]:
    seen: dict[str, Hypothesis] = {}
    for h in hypotheses:
        seen.setdefault(h.id, h)
    ranked = sorted(seen.values(), key=lambda h: h.rank)
    return [h.model_dump(mode="json") for h in ranked]


def conclusion_gaps(hypotheses: Sequence[Hypothesis]) -> list[str]:
    """What is missing before a conclusion can be trusted: competing causes, each settled with
    evidence. Judged here, not by the model, which tends to stop at the first that fits."""
    tested = [h for h in hypotheses if h.tested]
    gaps = []
    if len(tested) < MIN_TESTED:
        gaps.append(f"{len(tested)} hypotheses tested, at least {MIN_TESTED} needed")
    angles = {h.angle for h in tested}
    gaps += [
        f"nothing tested the possibility {text}"
        for angle, text in REQUIRED_ANGLES.items()
        if angle not in angles
    ]
    return gaps


def _same_call(
    action: Action, tool: Tool[Any] | None, earlier: Sequence[Evidence], now: datetime
) -> str | None:
    """The id of a recent identical call, if any (arguments compared after validation). A live
    check may be repeated after REPEAT_WINDOW_S; one whose answer can't change, never."""
    if tool is None:
        return None
    try:
        normalized = tool.args_model.model_validate(action.args).model_dump(mode="json")
    except ValidationError:
        return None
    for item in reversed(earlier):
        if item.tool == action.tool and item.args == normalized:
            age = (now - item.created_at).total_seconds()
            return item.id if not tool.live or age < REPEAT_WINDOW_S else None
    return None


class Nodes:
    def __init__(self, deps: Deps) -> None:
        self.deps = deps
        self._tools = {t.name: t for t in deps.tools}

    def triage(self, step: Step) -> dict[str, Any]:
        health = step.call_tool(Action(tool="health", purpose="automatic first look"))
        now = self.deps.clock()
        result = step.ask(prompts.triage(step.alert, health, now), Triage, "triage")
        step.log(
            "thought",
            f"Triage: {result.symptom} (affects {result.blast_radius}, {result.severity})",
        )
        return {"triage": result.model_dump(mode="json"), "route": "hypothesize"}

    def hypothesize(self, step: Step) -> dict[str, Any]:
        triage = step.triage
        assert triage is not None  # noqa: S101 - triage runs first
        query = f"{step.alert.title}. {triage.symptom}"[:300]
        args = {"query": query, "top_k": self.deps.profile.docs_top_k}
        docs = step.call_tool(Action(tool="docs", args=args, purpose="docs search"))
        health = step.all_evidence[0]
        messages = prompts.hypothesize(step.alert, triage, health, docs, self.deps.clock())
        result = step.ask(messages, Hypotheses, "hypothesize")
        hypotheses = _unique(result.hypotheses)
        step.log(
            "thought",
            "Hypotheses: " + "; ".join(f"{h['id']} {h['cause']}" for h in hypotheses),
        )
        return {"hypotheses": hypotheses, "route": "decide"}

    def decide(self, step: Step) -> dict[str, Any]:
        triage = step.triage
        assert triage is not None  # noqa: S101
        messages = prompts.decide(
            alert=step.alert,
            triage_result=triage,
            hypotheses=step.hypotheses,
            evidence=step.all_evidence,
            notes=step.notes,
            tools_text=prompts.describe_tools(self.deps.tools),
            # One call is reserved for verification until it has run.
            tool_calls_left=step.tool_calls_left - (0 if step.state.get("verify_rounds") else 1),
            now=self.deps.clock(),
            hint=step.state.get("hint", ""),
        )
        decision = step.ask(messages, Decision, "decide")
        known = {e.id for e in step.all_evidence}
        limit = self.deps.profile.note_chars
        notes = {k: v[:limit] for k, v in decision.notes.items() if k in known}
        step.log("thought", decision.thought)
        updates: dict[str, Any] = {
            "notes": notes,
            "hypotheses": _unique(decision.hypotheses),
            "hint": "",
        }
        if decision.conclude or decision.action is None:
            gap_rounds = step.state.get("gap_rounds", 0)
            gaps = conclusion_gaps(decision.hypotheses)
            # One call stays reserved for verification.
            if gaps and gap_rounds < self.deps.budget.max_gap_rounds and step.tool_calls_left > 1:
                step.log("thought", f"Not ready to conclude: {'; '.join(gaps)}.")
                hint = (
                    f"Not ready to conclude: {'; '.join(gaps)}. Test what is missing. Evidence "
                    "you already have may settle it: then record it for or against."
                )
                rejected = {"hint": hint, "gap_rounds": gap_rounds + 1}
                return {**updates, **rejected, "route": "decide", "pending": None}
            rounds = step.state.get("verify_rounds", 0)
            route = "verify" if rounds < self.deps.budget.max_verify_rounds else "report"
            return {**updates, "route": route, "pending": None}
        action = decision.action
        tool = self._tools.get(action.tool)
        repeat = _same_call(action, tool, step.all_evidence, self.deps.clock())
        if repeat:
            # Not run again, but it still costs a tool call, so a loop can't go on forever.
            step.tool_calls += 1
            step.log("thought", f"Skipped a repeat of {repeat} ({action.tool}).")
            hint = f"You already made that call just now: see {repeat}. Choose a different one."
            return {**updates, "route": "decide", "hint": hint, "pending": None}
        return {**updates, "route": "act", "pending": {"mode": "investigate", **_dump(action)}}

    def act(self, step: Step) -> dict[str, Any]:
        pending = step.state.get("pending") or {}
        action = Action.model_validate(pending)
        evidence = step.call_tool(action)
        failures = 0 if evidence.ok else step.state.get("tool_failures", 0) + 1
        updates: dict[str, Any] = {"tool_failures": failures}
        if failures >= self.deps.budget.max_consecutive_tool_failures:
            updates["stop_reason"] = f"tools kept failing ({failures} in a row): " + (
                evidence.content.splitlines()[0][:200] if evidence.content else "no output"
            )
        if pending.get("mode") == "verify":
            return {
                **updates,
                "route": "verify_judge",
                "pending": {**pending, "result": evidence.id},
            }
        return {**updates, "route": "decide", "pending": None}

    def verify(self, step: Step) -> dict[str, Any]:
        messages = prompts.verify_plan(
            hypotheses=step.hypotheses,
            evidence=step.all_evidence,
            notes=step.notes,
            tools_text=prompts.describe_tools(self.deps.tools),
        )
        plan = step.ask(messages, VerifyPlan, "verify")
        rounds = step.state.get("verify_rounds", 0) + 1
        if plan.action is None:
            step.log("thought", f"Nothing could contradict {plan.hypothesis}: {plan.contradiction}")
            return {"route": "report", "verify_rounds": rounds}
        step.log("thought", f"Trying to disprove {plan.hypothesis}: {plan.contradiction}")
        pending = {"mode": "verify", "contradiction": plan.contradiction, **_dump(plan.action)}
        return {"route": "act", "pending": pending, "verify_rounds": rounds}

    def verify_judge(self, step: Step) -> dict[str, Any]:
        pending = step.state.get("pending") or {}
        result = next(e for e in step.all_evidence if e.id == pending.get("result"))
        messages = prompts.verify_verdict(
            hypotheses=step.hypotheses,
            contradiction=str(pending.get("contradiction", "")),
            result=result,
        )
        verdict = step.ask(messages, VerifyVerdict, "verify_judge")
        notes = {
            k: v[: self.deps.profile.note_chars] for k, v in verdict.notes.items() if k == result.id
        }
        if verdict.contradicts:
            step.log("thought", f"Contradicted: {verdict.explanation}")
            hint = f"Verification contradicted the leading hypothesis: {verdict.explanation}"
            return {"notes": notes, "route": "decide", "hint": hint[:600], "pending": None}
        step.log("thought", f"Held up: {verdict.explanation}")
        return {"notes": notes, "route": "report", "pending": None}

    def report(self, step: Step) -> dict[str, Any]:
        exhausted = step.tool_calls_left <= 0
        latest = None if exhausted else self._latest_health(step)
        evidence = step.all_evidence
        ok = {e.id: e.ok for e in evidence}
        stop = "the tool-call budget was used up" if exhausted else None
        problems: list[str] = []
        for _ in range(self.deps.budget.max_report_attempts):
            messages = prompts.report(
                alert=step.alert,
                triage_result=step.triage,
                hypotheses=step.hypotheses,
                evidence=evidence,
                notes=step.notes,
                problems=problems,
                stop_reason=stop,
                latest=latest,
            )
            try:
                report = step.ask(messages, Report, "report")
            except Stop as stopped:
                # The report step ends the graph, so it writes the partial report itself.
                step.log("stop", stopped.reason)
                fallback = fallback_report(step, stopped.reason)
                return {"report": fallback.model_dump(mode="json"), "stop_reason": stopped.reason}
            report = report.model_copy(update={"generated_by": "model", "stop_reason": stop})
            problems = validate_report(report, ok)
            if not problems:
                step.log("report", f"Report accepted: {report.verdict}")
                return {"report": report.model_dump(mode="json"), "route": "done"}
            step.log("report", "Report rejected: " + "; ".join(problems)[:500])
        reason = "the report failed citation validation: " + "; ".join(problems)[:300]
        fallback = fallback_report(step, reason)
        step.log("report", "Fallback report (abstain).")
        return {"report": fallback.model_dump(mode="json"), "route": "done"}

    def _latest_health(self, step: Step) -> Evidence | None:
        """A new snapshot for the report when the last one is old: what was true at the start
        may be over, or still going on."""
        if "health" not in self._tools:
            return None
        last = max((e.created_at for e in step.all_evidence if e.tool == "health"), default=None)
        if last and (self.deps.clock() - last).total_seconds() < REPEAT_WINDOW_S:
            return None
        return step.call_tool(Action(tool="health", purpose="state just before the report"))

    def partial(self, step: Step) -> dict[str, Any]:
        reason = step.state.get("stop_reason") or "stopped"
        report = fallback_report(step, reason)
        step.log("report", f"Partial report: {reason}")
        return {"report": report.model_dump(mode="json"), "route": "done"}


def _dump(action: Action) -> dict[str, Any]:
    return action.model_dump(mode="json")


def fallback_report(step: Step, reason: str) -> Report:
    """What is known, without the model: an abstain citing what each piece of evidence showed."""
    notes = step.notes
    known = {e.id for e in step.all_evidence}
    facts = [Claim(text=f"{eid}: {note}", evidence=[eid]) for eid, note in notes.items()][:15]
    hypotheses = step.hypotheses
    ruled_out = [
        Claim(text=f"{h.id} ruled out: {h.cause}", evidence=[e for e in h.evidence if e in known])
        for h in hypotheses
        if h.status == "ruled_out"
    ]
    leading = next((h for h in hypotheses if h.status == "supported"), None)
    lead = f" Leading hypothesis (not confirmed): {leading.cause}." if leading else ""
    triage = step.triage
    return Report(
        verdict="abstain",
        summary=Claim(text=f"Stopped before a conclusion: {reason}.{lead}"[:700]),
        impact=Claim(text=(triage.symptom if triage else step.alert.title)[:700]),
        ruled_out=ruled_out[:10],
        known_facts=facts,
        evidence=[],
        confidence=0.0,
        generated_by="fallback",
        stop_reason=reason[:500],
    )


# --- Wiring ---------------------------------------------------------------------------------

STEPS = ("triage", "hypothesize", "decide", "act", "verify", "verify_judge", "report", "partial")


def build_graph(
    deps: Deps, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> CompiledStateGraph[State, None, State, State]:
    nodes = Nodes(deps)
    graph: StateGraph[State, None, State, State] = StateGraph(State)

    def node(name: str) -> Callable[[State], dict[str, Any]]:
        method: Callable[[Step], dict[str, Any]] = getattr(nodes, name)

        def run(state: State) -> dict[str, Any]:
            started = time.monotonic()
            step = Step(deps, state, name)
            try:
                updates = method(step)
            except Stop as stop:
                step.log("stop", stop.reason)
                updates = {"stop_reason": stop.reason}
            return step.finish(updates, time.monotonic() - started)

        return run

    def route(state: State) -> str:
        if state.get("stop_reason"):
            return "partial"
        target = state.get("route", "decide")
        used = (state.get("usage") or empty_usage())["tool_calls"]
        if target in ("decide", "act", "verify") and used >= deps.budget.max_tool_calls:
            return "report"
        # The last tool call is kept for verification: without it, a loop that spends the
        # whole budget would conclude without ever trying to disprove itself.
        unverified = state.get("verify_rounds", 0) == 0
        if target in ("decide", "act") and unverified and used >= deps.budget.max_tool_calls - 1:
            return "verify"
        return target

    for name in STEPS:
        graph.add_node(name, node(name))  # type: ignore[call-overload]
    graph.add_edge(START, "triage")
    for name in STEPS[:-2]:
        graph.add_conditional_edges(name, route, list(STEPS))
    graph.add_edge("report", END)
    graph.add_edge("partial", END)
    return graph.compile(checkpointer=checkpointer)
