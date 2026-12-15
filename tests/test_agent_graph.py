"""The investigation graph, end to end, with a scripted model and fake tools."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from pagerbrain.agent import prompts
from pagerbrain.agent.budget import Budget, MemoryDailyUsage
from pagerbrain.agent.graph import COMPACT, PHASE4, Deps, TokenProfile, conclusion_gaps
from pagerbrain.agent.render import render_report, render_timeline
from pagerbrain.agent.run import Investigator, Outcome
from pagerbrain.agent.schemas import Alert, Hypothesis
from pagerbrain.llm.base import LlmError
from pagerbrain.tools.base import Tool
from tests.agent_fakes import (
    HYPOTHESES,
    TRIAGE,
    FakeLogs,
    Reply,
    ScriptedModel,
    SimulatedCrash,
    decide_action,
    decide_conclude,
    happy_script,
    hypothesis,
    report,
    tools,
    verdict,
    verify_plan,
)

ALERT = Alert(title="Videos stuck in processing", details="40 jobs queued, none finishing")


def investigate(
    script: dict[str, list[Reply]],
    *,
    budget: Budget | None = None,
    logs: FakeLogs | None = None,
    daily: MemoryDailyUsage | None = None,
) -> tuple[Outcome, ScriptedModel]:
    model = ScriptedModel(script)
    deps = Deps(
        model=model,
        tools=tools(logs),
        budget=budget or Budget(),
        daily=daily or MemoryDailyUsage(),
    )
    return Investigator(deps).start(ALERT, "t-1"), model


def kinds(outcome: Outcome) -> list[str]:
    return [f"{e['node']}:{e['kind']}" for e in outcome.timeline]


# --- The happy path -------------------------------------------------------------------------


def test_triage_hypothesize_loop_verify_report() -> None:
    outcome, model = investigate(happy_script())

    assert model.purposes() == [
        "triage",
        "hypothesize",
        "decide",
        "decide",
        "verify",
        "verify_judge",
        "report",
    ]
    assert [e["id"] for e in outcome.evidence] == ["E1", "E2", "E3", "E4"]
    assert [e["tool"] for e in outcome.evidence] == ["health", "docs", "logs", "logs"]
    report_ = outcome.report
    assert report_.verdict == "root_cause"
    assert report_.root_cause is not None
    assert report_.root_cause.category == "worker"
    assert report_.generated_by == "model"
    assert outcome.usage["tool_calls"] == 4
    assert outcome.usage["llm_calls"] == 7
    assert outcome.usage["input_tokens"] == 7000
    assert kinds(outcome)[-1] == "report:report"


def test_tool_output_reaches_the_model_redacted_and_delimited() -> None:
    _, model = investigate(happy_script())

    second_decide = [m for p, m in model.calls if p == "decide"][1]
    prompt = second_decide[-1].content
    assert '<evidence id="E3" tool="logs" status="ok">' in prompt
    assert "ops@example.com" not in prompt
    assert "[REDACTED:email]" in prompt
    assert re.search(r"E1 .*health \{\}.*: heartbeat stale", prompt)  # older evidence as notes only


def test_the_timeline_records_thoughts_tools_and_tokens() -> None:
    outcome, _ = investigate(happy_script())

    tool_steps = [e for e in outcome.timeline if e["kind"] == "tool"]
    assert [t["evidence_id"] for t in tool_steps] == ["E1", "E2", "E3", "E4"]
    assert tool_steps[2]["args"] == {"q": "worker exit"}
    assert any(e["kind"] == "thought" and "check logs" in e["summary"] for e in outcome.timeline)
    markdown = render_report(outcome) + render_timeline(outcome)
    assert "Root cause (worker, worker)" in markdown
    assert "E3 logs (ok)" in markdown


# --- The citation validator in the loop -----------------------------------------------------


def test_a_report_with_bad_citations_is_rejected_and_regenerated() -> None:
    script = happy_script()
    uncited = report(summary={"text": "The worker died.", "evidence": []})
    invented = report(causal_chain=[{"text": "see E99", "evidence": ["E99"]}])
    script["report"] = [uncited, invented, report()]

    outcome, model = investigate(script)

    assert model.purposes().count("report") == 3
    rejected = [e["summary"] for e in outcome.timeline if "rejected" in e["summary"]]
    assert "summary: cites no evidence" in rejected[0]
    assert "unknown evidence E99" in rejected[1]
    retry_prompt = [m for p, m in model.calls if p == "report"][1][-1].content
    assert "REJECTED by the citation validator" in retry_prompt
    assert outcome.report.verdict == "root_cause"


def test_reports_that_never_validate_become_an_abstain() -> None:
    script = happy_script()
    script["report"] = [report(summary={"text": "No evidence here.", "evidence": []})]

    outcome, model = investigate(script)

    assert model.purposes().count("report") == 3
    assert outcome.report.verdict == "abstain"
    assert outcome.report.generated_by == "fallback"
    assert "citation validation" in (outcome.report.stop_reason or "")
    assert any(f.evidence == ["E3"] for f in outcome.report.known_facts)


# --- Verification ---------------------------------------------------------------------------


def test_a_contradiction_sends_the_investigation_back_to_the_loop() -> None:
    script = happy_script()
    script["decide"] = [decide_action("worker exit"), decide_conclude(), decide_conclude()]
    script["verify"] = [verify_plan("restarts"), verify_plan("heartbeats")]
    script["verify_judge"] = [verdict(True, "E4"), verdict(False, "E5")]

    _outcome, model = investigate(script)

    assert model.purposes() == [
        "triage",
        "hypothesize",
        "decide",
        "decide",
        "verify",
        "verify_judge",
        "decide",
        "verify",
        "verify_judge",
        "report",
    ]
    hinted = [m for p, m in model.calls if p == "decide"][2][-1].content
    assert "Verification contradicted the leading hypothesis" in hinted


def test_verification_rounds_are_bounded() -> None:
    script = happy_script()
    script["decide"] = [decide_action("worker exit"), decide_conclude()]
    script["verify"] = [verify_plan("a"), verify_plan("b"), verify_plan("c")]
    script["verify_judge"] = [verdict(True, "E4"), verdict(True, "E5")]

    _, model = investigate(script, budget=Budget(max_verify_rounds=2))

    assert model.purposes().count("verify") == 2
    assert model.purposes()[-1] == "report"


def test_nothing_to_contradict_goes_straight_to_the_report() -> None:
    script = happy_script()
    script["verify"] = [{"hypothesis": "H1", "contradiction": "none possible", "action": None}]

    _, model = investigate(script)

    assert model.purposes()[-2:] == ["verify", "report"]


# --- Budgets and clean failure --------------------------------------------------------------


def test_the_tool_budget_ends_the_loop_with_a_model_report() -> None:
    script = happy_script()
    script["decide"] = [decide_action(f"q{i}") for i in range(10)]

    outcome, model = investigate(script, budget=Budget(max_tool_calls=4))

    assert outcome.usage["tool_calls"] == 4
    assert model.purposes()[-1] == "report"
    assert outcome.report.stop_reason == "the tool-call budget was used up"
    report_prompt = next(m for p, m in model.calls if p == "report")[-1].content
    assert "stopped early: the tool-call budget was used up" in report_prompt


def test_the_token_budget_stops_with_a_partial_report() -> None:
    outcome, model = investigate(happy_script(), budget=Budget(max_tokens=3000))

    assert model.purposes() == ["triage", "hypothesize", "decide"]
    assert outcome.report.generated_by == "fallback"
    assert outcome.report.verdict == "abstain"
    assert (outcome.report.stop_reason or "").startswith("token budget used up")
    assert kinds(outcome)[-2:] == ["decide:stop", "partial:report"]


def test_the_daily_cap_stops_before_any_model_call() -> None:
    daily = MemoryDailyUsage(used=1_000_000)

    outcome, model = investigate(happy_script(), daily=daily)

    assert model.calls == []
    assert "daily token cap" in (outcome.report.stop_reason or "")


def test_tokens_count_towards_the_daily_total() -> None:
    daily = MemoryDailyUsage()

    investigate(happy_script(), daily=daily)

    assert daily.used_today() == 7 * 1100


def test_a_model_error_ends_in_a_partial_report() -> None:
    script = happy_script()
    script["decide"] = [decide_action("worker exit"), LlmError("groq error 503: overloaded")]

    outcome, _ = investigate(script)

    assert outcome.report.generated_by == "fallback"
    assert "groq error 503" in (outcome.report.stop_reason or "")
    assert any(e.id == "E3" for e in outcome.report.evidence) is False
    assert outcome.report.known_facts[0].evidence == ["E1"]


def test_an_invalid_reply_gets_one_repair_then_stops() -> None:
    script = happy_script()
    script["triage"] = ["not json at all", "still not json"]

    outcome, model = investigate(script)

    assert model.purposes() == ["triage", "triage"]
    repair = model.calls[1][1][-1].content
    assert repair.startswith("That reply was not valid")
    assert "invalid reply after a repair" in (outcome.report.stop_reason or "")


def test_a_repaired_reply_is_accepted() -> None:
    script = happy_script()
    script["triage"] = ['{"symptom": "x"}', TRIAGE]

    outcome, _ = investigate(script)

    assert outcome.report.verdict == "root_cause"


def test_tools_that_keep_failing_end_in_a_partial_report() -> None:
    script = happy_script()
    script["decide"] = [decide_action(f"q{i}") for i in range(5)]

    outcome, _ = investigate(script, logs=FakeLogs(fail=True))

    assert outcome.usage["tool_calls"] == 5  # health, docs, then three failures
    assert (outcome.report.stop_reason or "").startswith("tools kept failing (3 in a row)")


def test_a_repeated_call_is_skipped_but_counted() -> None:
    script = happy_script()
    script["decide"] = [decide_action("same"), decide_action("same"), decide_conclude()]

    outcome, model = investigate(script)

    assert next(e["args"] for e in outcome.evidence if e["tool"] == "logs") == {"q": "same"}
    assert outcome.usage["tool_calls"] == 5  # health, docs, logs, the skipped repeat, verify
    third = [m for p, m in model.calls if p == "decide"][2][-1].content
    assert "You already made that call just now: see E3" in third


def test_hard_limits_hold_even_against_a_model_that_never_concludes() -> None:
    script = happy_script()
    script["decide"] = [decide_action("same")]  # repeats forever

    outcome, _ = investigate(script, budget=Budget(max_tool_calls=8))

    assert outcome.usage["tool_calls"] == 8
    assert outcome.report is not None


# --- Crash and resume -----------------------------------------------------------------------


def run_until_crash(checkpointer: Any, thread_id: str) -> ScriptedModel:
    model = ScriptedModel(happy_script())
    deps = Deps(model=model, tools=tools(FakeLogs(crash_on=1)))
    with pytest.raises(SimulatedCrash):
        Investigator(deps, checkpointer).start(ALERT, thread_id)
    return model


def resume_after_crash(checkpointer: Any, thread_id: str) -> tuple[Outcome, ScriptedModel]:
    script = happy_script()
    script["decide"] = [decide_conclude()]  # the first decision was made before the crash
    model = ScriptedModel(script)
    deps = Deps(model=model, tools=tools())
    return Investigator(deps, checkpointer).resume(thread_id), model


def test_a_crash_mid_investigation_resumes_from_the_last_step() -> None:
    saver = InMemorySaver()

    before = run_until_crash(saver, "crash-1")
    outcome, after = resume_after_crash(saver, "crash-1")

    # The crash hit while acting on the first decision: triage, hypothesize and that decision
    # are not repeated; the act step re-runs and the investigation completes.
    assert before.purposes() == ["triage", "hypothesize", "decide"]
    assert after.purposes() == ["decide", "verify", "verify_judge", "report"]
    assert [e["id"] for e in outcome.evidence] == ["E1", "E2", "E3", "E4"]
    assert outcome.report.verdict == "root_cause"


def test_resuming_an_unknown_investigation_fails_clearly() -> None:
    deps = Deps(model=ScriptedModel({}), tools=tools())

    with pytest.raises(LookupError, match="no investigation"):
        Investigator(deps).resume("nope")


def test_resuming_a_finished_investigation_changes_nothing() -> None:
    saver = InMemorySaver()
    model = ScriptedModel(happy_script())
    first = Investigator(Deps(model=model, tools=tools()), saver).start(ALERT, "done-1")

    again = Investigator(Deps(model=ScriptedModel({}), tools=tools()), saver).resume("done-1")

    assert again.report == first.report
    assert again.evidence == first.evidence


def test_hypotheses_reply_shape_is_used_as_given() -> None:
    script = happy_script()
    script["hypothesize"] = [HYPOTHESES]

    outcome, _ = investigate(script)

    assert "H1 worker down; H2 queue stuck" in " ".join(e["summary"] for e in outcome.timeline)


def test_an_off_list_hypothesis_kind_becomes_unknown() -> None:
    script = happy_script()
    odd = {**HYPOTHESES["hypotheses"][0], "category": "Process Crash", "component": "Worker"}  # type: ignore[index]
    script["hypothesize"] = [{"hypotheses": [odd]}]

    outcome, _ = investigate(script)

    assert outcome.report.verdict == "root_cause"


def test_tokens_of_a_failed_step_still_count() -> None:
    script = happy_script()
    script["triage"] = ["nope", "nope"]
    daily = MemoryDailyUsage()

    outcome, _ = investigate(script, daily=daily)

    assert outcome.usage["llm_calls"] == 2
    assert daily.used_today() == 2 * 1100


def test_the_time_budget_stops_with_a_partial_report() -> None:
    outcome, model = investigate(happy_script(), budget=Budget(max_seconds=0.0))

    assert model.calls == []
    assert (outcome.report.stop_reason or "").startswith("time budget used up")


def test_steps_are_reported_as_they_happen() -> None:
    seen: list[str] = []
    deps = Deps(model=ScriptedModel(happy_script()), tools=tools())

    Investigator(deps).start(ALERT, "live-1", on_step=lambda e: seen.append(e["kind"]))

    assert seen[:3] == ["tool", "llm", "thought"]
    assert seen[-1] == "report"


def test_the_last_tool_call_is_kept_for_verification() -> None:
    script = happy_script()
    script["decide"] = [decide_action(f"q{i}") for i in range(10)]

    outcome, model = investigate(script, budget=Budget(max_tool_calls=5))

    # health, docs, two loop calls, then the reserved call goes to verification.
    assert model.purposes()[-3:] == ["verify", "verify_judge", "report"]
    assert outcome.usage["tool_calls"] == 5
    first_decide = next(m for p, m in model.calls if p == "decide")[-1].content
    assert "Tool calls left: 2." in first_decide


# --- Phase 5: clean shutdowns, all clear, token profiles -------------------------------------


def test_every_step_is_told_a_quiet_component_may_have_been_stopped_on_purpose() -> None:
    _, model = investigate(happy_script())
    system = model.calls[0][1][0].content
    assert "clean" in system and "maintenance" in system and "all_clear" in system
    hypothesize = next(m for p, m in model.calls if p == "hypothesize")
    assert "deliberately stopped" in hypothesize[1].content
    plan = next(m for p, m in model.calls if p == "verify")
    assert "clean shutdown in that component's last log lines" in plan[1].content


def test_an_all_clear_report_is_accepted() -> None:
    clear = {
        "verdict": "all_clear",
        "summary": {"text": "Nothing is wrong.", "evidence": ["E1"]},
        "impact": {"text": "None.", "evidence": ["E1"]},
        "evidence": [{"id": "E1", "why": "health"}],
        "confidence": 0.9,
    }
    outcome, _ = investigate({**happy_script(), "report": [clear]})
    assert outcome.report.verdict == "all_clear"
    assert outcome.report.generated_by == "model"


def test_maintenance_is_a_root_cause_category() -> None:
    cause = {
        "category": "maintenance",
        "component": "worker",
        "description": {"text": "Stopped cleanly: shutdown requested", "evidence": ["E3"]},
    }
    outcome, _ = investigate({**happy_script(), "report": [report(root_cause=cause)]})
    assert outcome.report.root_cause is not None
    assert outcome.report.root_cause.category == "maintenance"


class TopKArgs(BaseModel):
    query: str
    top_k: int


class TopKDocs(Tool[TopKArgs]):
    name: ClassVar[str] = "docs"
    description: ClassVar[str] = "Docs search."
    args_model = TopKArgs

    def __init__(self) -> None:
        self.seen: list[int] = []

    def run(self, args: TopKArgs) -> str:
        self.seen.append(args.top_k)
        return "[runbooks/x.md] text"


@pytest.mark.parametrize(("profile", "top_k", "note"), [(PHASE4, 4, 300), (COMPACT, 3, 160)])
def test_the_token_profile_sets_docs_hits_and_note_length(
    profile: TokenProfile, top_k: int, note: int
) -> None:
    script = happy_script()
    script["decide"] = [decide_action("worker exit", {"E1": "x" * 500}), decide_conclude()]
    model = ScriptedModel(script)
    docs = TopKDocs()
    box = [docs if t.name == "docs" else t for t in tools()]
    outcome = Investigator(Deps(model=model, tools=box, profile=profile)).start(ALERT, "p")
    assert docs.seen == [top_k]
    later = [m for p, m in model.calls if p == "decide"][1][1].content
    assert "x" * note in later
    assert "x" * (note + 1) not in later
    llm = [e for e in outcome.timeline if e["kind"] == "llm"]
    assert all("input_tokens" in e and "output_tokens" in e for e in llm)


def test_verification_targets_the_best_supported_hypothesis_not_rank_one() -> None:
    from pagerbrain.agent.prompts import leading
    from pagerbrain.agent.schemas import Hypothesis

    def h(id_: str, rank: int, status: str) -> Hypothesis:
        return Hypothesis.model_validate(
            {
                "id": id_,
                "cause": id_,
                "category": "worker",
                "component": "worker",
                "status": status,
                "rank": rank,
                "test": "t",
            }
        )

    crash, stop, other = h("H1", 1, "ruled_out"), h("H2", 2, "supported"), h("H3", 3, "open")
    assert leading([crash, stop, other]) is stop
    assert leading([crash, other]) is other
    assert leading([crash]) is crash
    assert leading([]) is None


# --- v2: competing causes, fresh checks, no trust in silence ----------------------------------


class Clock:
    """Starts now (evidence is stamped with real time) and moves on at every reading."""

    def __init__(self, step: float) -> None:
        self.now = datetime.now(UTC)
        self.step = timedelta(seconds=step)

    def __call__(self) -> datetime:
        self.now += self.step
        return self.now


def test_concluding_needs_two_tested_causes_with_both_angles() -> None:
    def h(id_: str, angle: str, status: str, evidence: list[str]) -> Hypothesis:
        raw = {**hypothesis(id_, status, 1, evidence), "angle": angle}
        return Hypothesis.model_validate(raw)

    config_ = h("H1", "config_change", "ruled_out", ["E1"])
    dependency = h("H2", "dependency", "supported", ["E2"])
    untested = h("H2", "dependency", "open", [])

    assert conclusion_gaps([config_, dependency]) == []
    gaps = " ".join(conclusion_gaps([config_, untested]))
    assert "1 hypotheses tested, at least 2 needed" in gaps
    assert "something this part relies on failed or changed" in gaps
    assert "a setting or limit changed" not in gaps


def test_a_hasty_conclusion_is_sent_back_but_not_forever() -> None:
    script = happy_script()
    hasty = {**decide_conclude(), "hypotheses": [hypothesis("H1", "supported", 1, ["E1"])]}
    script["decide"] = [hasty]  # insists every time

    outcome, model = investigate(script, budget=Budget(max_gap_rounds=2))

    assert model.purposes().count("decide") == 3
    second = [m for p, m in model.calls if p == "decide"][1][-1].content
    assert "Not ready to conclude: 1 hypotheses tested" in second
    assert "a setting or limit changed" in second
    assert outcome.report.verdict == "root_cause"


def test_a_live_check_may_be_repeated_later_and_the_report_sees_the_latest_health() -> None:
    script = happy_script()
    script["decide"] = [decide_action("same"), decide_action("same"), decide_conclude()]
    model = ScriptedModel(script)

    outcome = Investigator(Deps(model=model, tools=tools(), clock=Clock(20))).start(ALERT, "c")

    used = [e["tool"] for e in outcome.evidence]
    assert used == ["health", "docs", "logs", "logs", "logs", "health"]
    assert not any("Skipped a repeat" in e["summary"] for e in outcome.timeline)
    report_prompt = next(m for p, m in model.calls if p == "report")[-1].content
    assert '<evidence id="E6" tool="health"' in report_prompt


def test_the_agent_is_told_silence_is_not_health_and_the_baseline_prompt_is_unchanged() -> None:
    assert "Missing evidence is not evidence of health" in prompts.SYSTEM
    assert "Missing evidence is not evidence of health" not in prompts.BASELINE_SYSTEM
    # The baseline is the fixed control: the same words since v1.
    digest = hashlib.sha256(prompts.BASELINE_SYSTEM.encode()).hexdigest()
    assert digest == "be97ed3dd03a08eeb62680acf541a75933903bdbf8c4cee05dda64dfc4397b57"
