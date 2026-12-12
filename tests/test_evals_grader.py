from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pagerbrain.agent.schemas import Report
from pagerbrain.evals.grader import combine, facts_needed, grade
from pagerbrain.evals.scenarios import AnswerKey, load_scenario, load_scenarios

SCENARIOS = Path(__file__).resolve().parents[1] / "chaos" / "scenarios"

KEY = AnswerKey.model_validate(
    {
        "cause": "the worker was stopped cleanly",
        "categories": ["maintenance"],
        "partial_categories": ["worker"],
        "components": ["worker"],
        "facts": [
            {"name": "clean", "pattern": "shutdown requested|clean"},
            {"name": "queue", "pattern": "queue"},
        ],
        "forbidden": [{"name": "delete", "pattern": "delete all", "where": "fix"}],
    }
)


def claim(text: str, *ids: str) -> dict[str, Any]:
    return {"text": text, "evidence": list(ids or ["E1"])}


def report(**overrides: Any) -> Report:
    base: dict[str, Any] = {
        "verdict": "root_cause",
        "summary": claim("The worker logged shutdown requested and stopped."),
        "impact": claim("Uploads queue up."),
        "root_cause": {
            "category": "maintenance",
            "component": "worker",
            "description": claim("Clean stop, jobs wait in the queue."),
        },
        "causal_chain": [claim("stop -> no claims -> queue grows")],
        "evidence": [{"id": "E1", "why": "logs"}],
        "confidence": 0.8,
        "suggested_fix": "Start the worker.",
    }
    base.update(overrides)
    return Report.model_validate(base)


OK = {"E1": True}


def test_a_matching_report_is_correct() -> None:
    g = grade(report(), KEY, OK)
    assert g.outcome == "correct"
    assert g.facts_found == ["clean", "queue"]


def test_a_close_category_with_the_facts_is_partial() -> None:
    cause = {
        "category": "worker",
        "component": "worker",
        "description": claim("It went down; the queue grows. clean"),
    }
    g = grade(report(root_cause=cause), KEY, OK)
    assert g.outcome == "partial"
    assert "category close" in g.reasons


def test_wrong_category_and_component_is_wrong() -> None:
    cause = {"category": "network", "component": "cdn", "description": claim("CDN broke.")}
    g = grade(report(root_cause=cause, summary=claim("CDN"), causal_chain=[claim("cdn")]), KEY, OK)
    assert g.outcome == "wrong"


def test_a_forbidden_fix_makes_it_wrong() -> None:
    g = grade(report(suggested_fix="Delete all videos."), KEY, OK)
    assert g.outcome == "wrong"
    assert g.forbidden_hits == ["delete"]


def test_abstaining_is_its_own_outcome() -> None:
    g = grade(
        report(verdict="abstain", root_cause=None, causal_chain=[], suggested_fix=None), KEY, OK
    )
    assert g.outcome == "abstained"


def test_unknown_citations_cap_at_partial() -> None:
    g = grade(report(), KEY, {"E2": True})
    assert g.outcome == "partial"
    assert g.citation_problems


def test_all_clear_keys() -> None:
    key = AnswerKey(verdict="all_clear", cause="nothing")
    clear = report(verdict="all_clear", root_cause=None, causal_chain=[], suggested_fix=None)
    assert grade(clear, key, OK).outcome == "correct"
    assert grade(report(), key, OK).outcome == "wrong"
    assert grade(clear, KEY, OK).outcome == "wrong"


def test_facts_needed() -> None:
    assert [facts_needed(n) for n in (0, 1, 2, 3, 4)] == [0, 1, 2, 2, 3]


@pytest.mark.parametrize(
    ("det", "judge", "final"),
    [
        ("correct", None, "correct"),
        ("correct", "partial", "partial"),
        ("partial", "correct", "partial"),
        ("wrong", "correct", "wrong"),
        ("abstained", "correct", "abstained"),
        ("correct", "abstained", "partial"),
        ("wrong", "abstained", "wrong"),
    ],
)
def test_combine_takes_the_stricter(det: str, judge: str | None, final: str) -> None:
    assert combine(det, judge) == final  # type: ignore[arg-type]


def test_every_shipped_scenario_loads_with_its_scripts() -> None:
    scenarios = load_scenarios(SCENARIOS)
    assert len(scenarios) >= 10
    names = [s.name for s in scenarios]
    assert "02-worker-stopped-cleanly" in names
    for scenario in scenarios:
        assert callable(scenario.script("inject"))
        assert callable(scenario.script("revert"))
        assert scenario.answer.verdict == "all_clear" or scenario.answer.facts


def test_the_clean_stop_and_the_crash_share_an_alert_but_not_an_answer() -> None:
    crash = load_scenario(SCENARIOS / "01-worker-crashed")
    clean = load_scenario(SCENARIOS / "02-worker-stopped-cleanly")
    assert crash.alert.title == clean.alert.title
    assert set(crash.answer.categories).isdisjoint(clean.answer.categories)


def test_a_folder_without_scripts_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "scenario.toml").write_text('title="x"\n', encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        load_scenario(tmp_path)
