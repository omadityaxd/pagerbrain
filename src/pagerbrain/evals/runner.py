"""The eval runner: every scenario, N times, for one or more models; resumable.

Each finished run is written at once to evals/results/<model>/<profile>/<scenario>/run-<n>.json
and skipped next time, so the runner can be stopped at any point (Ctrl-C, a reboot, a quota)
and started again with the same command: it reverts a fault left injected by an interrupted
run, redoes that run from the start, and carries on.

One run: reset the lab, warm it up, inject the fault, keep traffic flowing, wait until the
symptom is visible, then run the agent and the baseline on the same live incident, revert,
and grade both. A free tier's daily quota stops a run partway: the runner throws that run
away, waits until the quota resets, and repeats it. A run cut short by a suspended laptop or a
provider outage is thrown away too, so no reported number comes from an interrupted run.

Several models share the one lab by taking turns (`run_agents`): the first has priority, and
the next one works while it waits for its quota.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pagerbrain.agent import AGENT_VERSION
from pagerbrain.agent.budget import Budget, MemoryDailyUsage
from pagerbrain.agent.graph import PROFILES, Deps
from pagerbrain.agent.run import Investigator, Outcome
from pagerbrain.agent.schemas import Alert, Report
from pagerbrain.config import LlmProvider, Settings
from pagerbrain.evals import baseline as baseline_mod
from pagerbrain.evals.awake import SuspendWatch, keep_awake
from pagerbrain.evals.grader import Grade, combine, grade
from pagerbrain.evals.judge import judge
from pagerbrain.evals.prices import estimate_usd
from pagerbrain.evals.scenarios import Scenario
from pagerbrain.lab import env as lab_env
from pagerbrain.lab.faults import Faults
from pagerbrain.lab.stack import Lab
from pagerbrain.lab.traffic import Background, Traffic
from pagerbrain.llm import build_chat_model
from pagerbrain.llm.base import ChatModel
from pagerbrain.tools import build_baseline_tools, build_tools

log = logging.getLogger("pagerbrain.evals")

RESULT_VERSION = 1
WARMUP_READY_TIMEOUT_S = 180
MAX_RUN_ATTEMPTS = 3
RATE_LIMIT_DEFAULT_WAIT_S = 15 * 60
RATE_LIMIT_MAX_WAIT_S = 25 * 3600  # a daily quota, plus the hour a clock change can add
ERROR_WAIT_S = 30
_RATE_LIMITED = re.compile(
    r"rate-limited|error 429|HTTP 429|error 5\d\d|unreachable", re.IGNORECASE
)
_OUT_OF_TIME = re.compile(r"out of time|time budget", re.IGNORECASE)
_ASKED_WAIT = re.compile(r"asked to wait (\d+) s")
_RETRY_WAIT = re.compile(r"retrying in ([\d.]+) s")


class RateLimited(Exception):  # noqa: N818 - a signal to wait, not a failure
    def __init__(self, message: str) -> None:
        super().__init__(message)
        asked = [int(m) for m in _ASKED_WAIT.findall(message)]
        self.wait_s = min(max(asked, default=RATE_LIMIT_DEFAULT_WAIT_S) + 30, RATE_LIMIT_MAX_WAIT_S)


class Interrupted(Exception):  # noqa: N818 - a signal to repeat the run
    """The run hit the time budget. At 30 minutes against the usual 2 to 5, that means a
    suspended machine or waits on the provider, not the agent's own work."""


class Suspended(Exception):  # noqa: N818 - a signal to repeat the run
    """The machine slept during the run. Repeated as often as it takes."""


def check_not_cut_short(reason: str) -> None:
    """Raise if a model call ended for a reason that says nothing about the agent."""
    if _RATE_LIMITED.search(reason):
        raise RateLimited(reason)
    if _OUT_OF_TIME.search(reason):
        raise Interrupted(reason)


class SetupFailed(Exception):  # noqa: N818 - names the outcome it records
    """The lab never showed the symptom: the run measures nothing about the agent."""


@dataclass(frozen=True)
class RunSpec:
    provider: LlmProvider
    model: str | None = None
    reasoning_effort: str | None = None
    profile: str = "compact"
    judge_provider: LlmProvider | None = None
    judge_model: str | None = None
    repeats: int = 2
    baseline: bool = True
    max_seconds: float = 1800.0


def slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9.-]+", "_", text).strip("_")


class WaitCounter(logging.Handler):
    """Adds up the seconds the LLM client spent waiting on rate limits (it logs each wait)."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seconds = 0.0

    def emit(self, record: logging.LogRecord) -> None:
        match = _RETRY_WAIT.search(record.getMessage())
        if match:
            self.seconds += float(match.group(1))


class EvalRunner:
    def __init__(
        self,
        lab: Lab,
        settings: Settings,
        spec: RunSpec,
        results_root: Path,
        say: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.lab = lab
        self.spec = spec
        self.say = say
        self.sleep = sleep
        self._base = settings.model_copy(update={"llm_reasoning_effort": spec.reasoning_effort})
        self.model: ChatModel = build_chat_model(self.settings, spec.provider, spec.model)
        self.judge_model: ChatModel | None = (
            build_chat_model(self.settings, spec.judge_provider, spec.judge_model)
            if spec.judge_provider
            else None
        )
        effort = f"-{spec.reasoning_effort}" if spec.reasoning_effort else ""
        if self.judge_model is not None and self.judge_model.name == self.model.name:
            raise ValueError(f"{self.model.name} cannot judge its own reports: pick another judge")
        self._failures: dict[Path, int] = {}
        profile = f"{spec.profile}{effort}-{AGENT_VERSION}"  # v1 runs have no version suffix
        self.folder = results_root / slug(self.model.name) / profile

    @property
    def settings(self) -> Settings:
        """Pointed at the lab as it is now: every reset creates a new publishable key."""
        state = self.lab.state
        return lab_env.lab_settings(self._base, state.reader_password, state.publishable_key)

    # --- the loop ---------------------------------------------------------------------------
    def result_path(self, scenario: Scenario, n: int) -> Path:
        return self.folder / scenario.name / f"run-{n}.json"

    def run(self, scenarios: list[Scenario]) -> None:
        run_agents([self], scenarios)

    def next_run(self, scenarios: list[Scenario]) -> tuple[Scenario, int] | None:
        """The first run without a saved result, or None when all are done."""
        for scenario in scenarios:
            for n in range(1, self.spec.repeats + 1):
                if not self.result_path(scenario, n).exists():
                    return scenario, n
        return None

    def recover(self, by_name: dict[str, Scenario]) -> None:
        """A fault left injected by an interrupted run: revert it before anything else."""
        active = self.lab.state.active_fault
        if not active:
            return
        self.say(f"[recover] reverting {active}, left injected by an interrupted run")
        scenario = by_name.get(active)
        if scenario is not None:
            self._revert(scenario, self._faults())
        self.lab.state.active_fault = ""
        self.lab.save()

    def attempt(self, scenario: Scenario, n: int) -> float:
        """One try at a run. Returns 0 when its result is saved, or the seconds to wait before
        trying it again."""
        path = self.result_path(scenario, n)
        try:
            with SuspendWatch() as watch:
                try:
                    result = self.run_once(scenario, n)
                finally:
                    if slept := watch.suspended_s:
                        raise Suspended(f"the machine slept for {slept / 60:.0f} min")
        except RateLimited as limited:
            self.say(
                f"[quota] {limited}; {self.model.name} waits {limited.wait_s / 60:.0f} min, "
                f"then repeats {scenario.name} run {n}"
            )
            return float(limited.wait_s)
        except Suspended as slept_error:
            self.say(f"[slept] {slept_error}; repeating {scenario.name} run {n}")
            return ERROR_WAIT_S
        except SetupFailed as failed:
            result = self._not_graded(scenario, n, "setup_failed", str(failed))
        except Exception as error:
            failures = self._failures[path] = self._failures.get(path, 0) + 1
            self.say(f"[error] {scenario.name} run {n}: {error!r} (attempt {failures})")
            if failures < MAX_RUN_ATTEMPTS:
                return ERROR_WAIT_S
            result = self._not_graded(scenario, n, "error", traceback.format_exc())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        self.say(f"[saved] {path}")
        return 0.0

    @staticmethod
    def _not_graded(scenario: Scenario, n: int, status: str, error: str) -> dict[str, Any]:
        """A run that measured nothing about the agent: saved, excluded from the scores."""
        return {
            "version": RESULT_VERSION,
            "scenario": scenario.name,
            "run": n,
            "status": status,
            "error": error,
        }

    # --- one run ----------------------------------------------------------------------------
    def _faults(self) -> Faults:
        traffic = Traffic(
            lab_env.api_url(), self.lab.state.publishable_key, self.lab.state.secret_key
        )
        return Faults(self.lab, traffic)

    def _revert(self, scenario: Scenario, faults: Faults) -> None:
        try:
            scenario.script("revert")(faults)
        except Exception:
            self.say(f"[warn] revert of {scenario.name} failed:\n{traceback.format_exc()}")

    @contextlib.contextmanager
    def _incident(self, scenario: Scenario) -> Iterator[tuple[datetime, float, Faults]]:
        """The lab reset and broken, with traffic flowing, from the moment the symptom shows.
        Reverted at the end whatever happens."""
        self.lab.reset()
        faults = self._faults()
        self._warm_up(scenario, faults)
        self.lab.state.active_fault = scenario.name
        self.lab.save()
        injected_at = datetime.now(UTC)
        try:
            scenario.script("inject")(faults)
            self.sleep(scenario.traffic.quiet_after_inject_s)
            plan = scenario.traffic
            with Background(
                faults.traffic,
                self.lab.clip_path,
                browse_every_s=plan.browse_every_s,
                upload_every_s=plan.upload_every_s,
                title=plan.upload_title,
            ):
                yield injected_at, self._wait_for_symptom(scenario, injected_at), faults
        finally:
            self._revert(scenario, faults)
            self.lab.state.active_fault = ""
            self.lab.save()

    def run_once(self, scenario: Scenario, n: int) -> dict[str, Any]:
        self.say(f"[run] {scenario.name} run {n} with {self.model.name}")
        with self._incident(scenario) as (injected_at, symptom_after, faults):
            agent, base = self._investigate(scenario)
        return self._result(
            scenario, n, injected_at, symptom_after, agent, base, asdict(faults.traffic.stats)
        )

    def check(self, scenario: Scenario) -> str:
        """Does the fault show its symptom? No model is called, and nothing about what an
        investigation would find is printed, so held-out scenarios can be checked too."""
        try:
            with self._incident(scenario) as (_, symptom_after, _faults):
                return f"ok: symptom after {symptom_after:.0f} s"
        except SetupFailed as failed:
            return f"FAILED: {failed}"

    def _warm_up(self, scenario: Scenario, faults: Faults) -> None:
        ids = [
            faults.upload(title=f"warm-up {i + 1}") for i in range(scenario.traffic.warmup_uploads)
        ]
        deadline = time.monotonic() + WARMUP_READY_TIMEOUT_S
        while ids and time.monotonic() < deadline:
            rows = self.lab.admin(
                "select count(*) from reelplane.videos where id = any(%s::uuid[]) "
                "and status in ('ready', 'failed')",
                (ids,),
            )
            if rows[0][0] == len(ids):
                break
            self.sleep(2)
        else:
            if ids:
                raise SetupFailed("warm-up uploads were not processed in time")
        for _ in range(3):
            faults.traffic.browse()

    def _wait_for_symptom(self, scenario: Scenario, injected_at: datetime) -> float:
        ready = scenario.ready
        while True:
            elapsed = (datetime.now(UTC) - injected_at).total_seconds()
            if elapsed >= ready.min_wait_s:
                rows = self.lab.admin(ready.sql)
                if rows and rows[0][0]:
                    return round(elapsed, 1)
            if elapsed > ready.timeout_s:
                raise SetupFailed(f"symptom not visible after {ready.timeout_s:.0f} s")
            self.sleep(5)

    def _deps(self) -> Deps:
        budget = Budget(
            max_tool_calls=self.settings.agent_max_tool_calls,
            max_tokens=self.settings.agent_max_tokens,
            max_seconds=self.spec.max_seconds,
            daily_tokens=10**12,  # the provider's own quota is what stops an eval
        )
        return Deps(
            model=self.model,
            tools=build_tools(self.settings),
            budget=budget,
            daily=MemoryDailyUsage(),
            profile=PROFILES[self.spec.profile],
        )

    def _investigate(self, scenario: Scenario) -> tuple[dict[str, Any], dict[str, Any] | None]:
        alert = scenario.alert.model_copy(update={"fired_at": datetime.now(UTC)})
        waits = WaitCounter()
        llm_log = logging.getLogger("pagerbrain.llm")
        llm_log.addHandler(waits)
        try:
            started = time.monotonic()
            outcome = Investigator(self._deps()).start(alert, on_step=self._step)
            seconds = time.monotonic() - started
            stop = outcome.report.stop_reason or ""
            if outcome.report.generated_by == "fallback":
                check_not_cut_short(stop)
            agent = self._agent_result(scenario, outcome, seconds, waits.seconds)
            base = self._baseline(scenario, alert) if self.spec.baseline else None
        finally:
            llm_log.removeHandler(waits)
        return agent, base

    def _step(self, entry: dict[str, Any]) -> None:
        if entry.get("kind") in {"tool", "llm", "report"}:
            self.say(
                f"    {entry.get('node')}: {entry.get('kind')} {entry.get('summary', '')}"[:160]
            )

    # --- grading ----------------------------------------------------------------------------
    def _grade(
        self, scenario: Scenario, report: Report, evidence_ok: dict[str, bool]
    ) -> dict[str, Any]:
        deterministic: Grade = grade(report, scenario.answer, evidence_ok)
        verdict = None
        judge_usage = None
        judge_error = None
        if self.judge_model is not None:
            try:
                judgement, usage = judge(self.judge_model, report, scenario.answer)
                verdict, judge_usage = judgement.model_dump(), asdict(usage)
            except Exception as error:
                judge_error = f"{type(error).__name__}: {error}"
        final = combine(deterministic.outcome, verdict["outcome"] if verdict else None)
        return {
            "outcome": final,
            "deterministic": deterministic.to_json(),
            "judge": verdict,
            "judge_model": self.judge_model.name if self.judge_model else None,
            "judge_usage": judge_usage,
            "judge_error": judge_error,
        }

    def _agent_result(
        self, scenario: Scenario, outcome: Outcome, seconds: float, waited: float
    ) -> dict[str, Any]:
        evidence_ok = {e["id"]: bool(e["ok"]) for e in outcome.evidence}
        usage = outcome.usage
        tokens_in, tokens_out = usage["input_tokens"], usage["output_tokens"]
        return {
            "grade": self._grade(scenario, outcome.report, evidence_ok),
            "report": outcome.report.model_dump(mode="json"),
            "seconds": round(seconds, 1),
            "rate_limit_wait_s": round(waited, 1),
            "llm_calls": usage["llm_calls"],
            "tool_calls": usage["tool_calls"],
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "tokens": tokens_in + tokens_out,
            "estimated_usd": estimate_usd(self.model.name, tokens_in, tokens_out),
            "timeline": outcome.timeline,
            "evidence": [{k: e[k] for k in ("id", "tool", "args", "ok")} for e in outcome.evidence],
        }

    def _baseline(self, scenario: Scenario, alert: Alert) -> dict[str, Any]:
        result = baseline_mod.run_baseline(
            self.model,
            build_baseline_tools(self.settings),
            alert,
            now=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        if result.error:
            check_not_cut_short(result.error)
        tokens_in, tokens_out = result.usage.input_tokens, result.usage.output_tokens
        out: dict[str, Any] = {
            "seconds": round(result.seconds, 1),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "tokens": tokens_in + tokens_out,
            "estimated_usd": estimate_usd(self.model.name, tokens_in, tokens_out),
            "error": result.error,
        }
        if result.report is None:
            out["grade"] = {
                "outcome": "wrong",
                "reason": "no valid report",
                "deterministic": None,
                "judge": None,
            }
            return out
        out["grade"] = self._grade(
            scenario, result.report, {result.evidence.id: result.evidence.ok}
        )
        out["report"] = result.report.model_dump(mode="json")
        return out

    def _result(
        self,
        scenario: Scenario,
        n: int,
        injected_at: datetime,
        symptom_after: float,
        agent: dict[str, Any],
        base: dict[str, Any] | None,
        traffic: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "version": RESULT_VERSION,
            "status": "done",
            "scenario": scenario.name,
            "run": n,
            "agent_version": AGENT_VERSION,
            "holdout": scenario.holdout,
            "model": self.model.name,
            "reasoning_effort": self.spec.reasoning_effort,
            "profile": self.spec.profile,
            "injected_at": injected_at.isoformat(),
            "symptom_visible_after_s": symptom_after,
            "finished_at": datetime.now(UTC).isoformat(),
            "agent": agent,
            "baseline": base,
            "traffic": {k: v for k, v in traffic.items() if k != "errors"},
        }


def run_agents(
    runners: Sequence[EvalRunner],
    scenarios: list[Scenario],
    clock: Callable[[], float] = time.time,
) -> None:
    """Every runner's missing runs, one at a time on the lab they share. Earlier runners go
    first; a later one gets the lab only while those before it wait (or are finished)."""
    lead = runners[0]
    if any(r.lab is not lead.lab for r in runners):
        raise ValueError("runners taking turns must share one lab")
    ready_at = {id(r): 0.0 for r in runners}
    with lead.lab.exclusive(), keep_awake():
        lead.recover({s.name: s for s in scenarios})
        while True:
            pending = [(r, todo) for r in runners if (todo := r.next_run(scenarios))]
            if not pending:
                return
            now = clock()
            runner, (scenario, n) = next(
                ((r, todo) for r, todo in pending if ready_at[id(r)] <= now),
                min(pending, key=lambda item: ready_at[id(item[0])]),
            )
            if (wait := ready_at[id(runner)] - now) > 0:
                runner.sleep(wait)
            again_in = runner.attempt(scenario, n)
            ready_at[id(runner)] = clock() + again_in  # counted from the end of the attempt
