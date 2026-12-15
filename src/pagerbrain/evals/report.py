"""Summarise saved results: one table per model, token profile, agent version, and tuned or
held-out scenarios, never mixed.

Every number in a table comes from runs of that one model. Means are shown with their spread
(standard deviation over runs; "±0" with one run means "not measured", not "no spread").
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

OUTCOMES = ("correct", "partial", "wrong", "abstained")
HOLDOUT_LABEL = ", held-out scenarios"


def load_results(root: Path) -> dict[str, list[dict[str, Any]]]:
    """{"<model>/<profile>": [run, ...]} for every finished run under `root`."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for path in sorted(root.glob("*/*/*/run-*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        group = f"{path.parts[-4]}/{path.parts[-3]}"
        if data.get("holdout"):
            group += HOLDOUT_LABEL
        data["_path"] = str(path)
        groups[group].append(data)
    return dict(groups)


def _mean_sd(values: list[float]) -> str:
    if not values:
        return "-"
    mean = statistics.fmean(values)
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{mean:,.0f} ± {sd:,.0f}"


def _counts(runs: list[dict[str, Any]], side: str) -> Counter[str]:
    return Counter(r[side]["grade"]["outcome"] for r in runs if r.get(side))


def _score(counts: Counter[str]) -> str:
    total = sum(counts.values())
    if not total:
        return "-"
    parts = " / ".join(str(counts.get(o, 0)) for o in OUTCOMES)
    return f"{counts.get('correct', 0) / total:.0%} ({parts})"


def summarise(group: str, runs: list[dict[str, Any]]) -> str:
    done = [r for r in runs if r.get("status") == "done"]
    skipped = [r for r in runs if r.get("status") != "done"]
    model = done[0]["model"] if done else group
    lines = [f"## {model} ({group.split('/', 1)[1]})", ""]
    lines.append(
        f"{len(done)} graded runs over {len({r['scenario'] for r in done})} scenarios"
        + (
            f"; {len(skipped)} runs where the lab never showed the symptom (excluded)"
            if skipped
            else ""
        )
        + ". Outcomes: correct / partial / wrong / abstained."
    )
    lines += ["", "| | Agent | Baseline (alert + last 50 log lines) |", "|---|---|---|"]
    agent, base = _counts(done, "agent"), _counts(done, "baseline")
    lines.append(f"| Correct | {_score(agent)} | {_score(base)} |")

    def metric(side: str, key: str) -> str:
        return _mean_sd(
            [float(r[side][key]) for r in done if r.get(side) and r[side].get(key) is not None]
        )

    for label, key in (("Tokens per run", "tokens"), ("Seconds per run", "seconds")):
        lines.append(f"| {label} | {metric('agent', key)} | {metric('baseline', key)} |")
    lines.append(f"| Rate-limit wait, s | {metric('agent', 'rate_limit_wait_s')} | - |")
    lines.append(f"| Tool calls | {metric('agent', 'tool_calls')} | 0 |")
    lines.append(f"| LLM calls | {metric('agent', 'llm_calls')} | 1 |")
    cost = [r["agent"]["estimated_usd"] for r in done if r["agent"].get("estimated_usd")]
    if cost:
        lines.append(f"| Est. cost at list price | ${statistics.fmean(cost):.4f} | - |")
    lines += ["", "| Scenario | Agent runs | Baseline runs | Agent tokens |", "|---|---|---|---|"]
    by_scenario: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in done:
        by_scenario[r["scenario"]].append(r)
    for name, rs in sorted(by_scenario.items()):
        a = ", ".join(r["agent"]["grade"]["outcome"] for r in rs)
        b = ", ".join(r["baseline"]["grade"]["outcome"] for r in rs if r.get("baseline"))
        tokens = _mean_sd([float(r["agent"]["tokens"]) for r in rs])
        lines.append(f"| {name} | {a} | {b or '-'} | {tokens} |")
    lines += ["", "### Not correct, and why", ""]
    for r in done:
        for side in ("agent", "baseline"):
            result = r.get(side)
            if not result or result["grade"]["outcome"] == "correct":
                continue
            lines.append(_failure_line(r, side, result))
    return "\n".join(lines)


def _failure_line(run: dict[str, Any], side: str, result: dict[str, Any]) -> str:
    g = result["grade"]
    det = g.get("deterministic") or {}
    report = result.get("report") or {}
    cause = report.get("root_cause") or {}
    said = (cause.get("description") or {}).get("text") or report.get("summary", {}).get(
        "text", "(no report)"
    )
    judged = (g.get("judge") or {}).get("reason", "")
    where = f"{cause.get('category', report.get('verdict', '-'))}/{cause.get('component', '-')}"
    return (
        f"- **{run['scenario']} run {run['run']}, {side}: {g['outcome']}.** Said ({where}): "
        f"{said[:300]} — grader: {'; '.join(det.get('reasons', [])) or g.get('reason', '')}"
        + (f" — judge: {judged[:300]}" if judged else "")
    )


def write_report(root: Path, out: Path | None = None) -> str:
    groups = load_results(root)
    if not groups:
        return "No results yet."
    text = "\n\n".join(summarise(g, runs) for g, runs in sorted(groups.items()))
    if out:
        out.write_text(text + "\n", encoding="utf-8")
    return text
