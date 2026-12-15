"""Apply the current answer keys to runs already saved, agent and baseline alike.

When a key or a rule turns out to be wrong, the saved reports are graded again by the fixed
rules; the judge's verdict on each report is kept. A changed grade keeps the one it replaces
under `before_regrade`, so every change can be seen in the file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pagerbrain.agent.schemas import Report
from pagerbrain.evals.grader import combine, grade
from pagerbrain.evals.scenarios import AnswerKey, load_scenario

BASELINE_EVIDENCE = {"E1": True}


def regrade_side(side: dict[str, Any], key: AnswerKey, evidence_ok: dict[str, bool]) -> bool:
    """Regrades one report in place; True if its rule-based grade changed."""
    old = side["grade"]
    if not side.get("report") or not old.get("deterministic"):
        return False
    new = grade(Report.model_validate(side["report"]), key, evidence_ok)
    if new.to_json() == old["deterministic"]:
        return False
    judge = old.get("judge")
    side["grade"] = {
        **old,
        "outcome": combine(new.outcome, judge["outcome"] if judge else None),
        "deterministic": new.to_json(),
        "before_regrade": old.get("before_regrade")
        or {"outcome": old["outcome"], "deterministic": old["deterministic"]},
    }
    return True


def regrade_results(results: Path, scenarios: Path) -> list[str]:
    """Regrades every finished run under `results`; one line per changed report."""
    lines = []
    for path in sorted(results.glob("*/*/*/run-*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        if run.get("status") != "done":
            continue
        key = load_scenario(scenarios / run["scenario"]).answer
        agent_evidence = {e["id"]: bool(e["ok"]) for e in run["agent"]["evidence"]}
        changed = False
        for name, evidence in (("agent", agent_evidence), ("baseline", BASELINE_EVIDENCE)):
            side = run.get(name)
            if not side:
                continue
            before = side["grade"]["outcome"]
            if regrade_side(side, key, evidence):
                changed = True
                after = side["grade"]["outcome"]
                where = "/".join(path.parts[-4:-1])
                lines.append(f"{where} run {run['run']}, {name}: {before} -> {after}")
        if changed:
            path.write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")
    return lines
