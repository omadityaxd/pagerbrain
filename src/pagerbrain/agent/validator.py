"""The citation validator: no claim without evidence.

A model-written report is rejected (and regenerated, a bounded number of times) when:
- a claim cites no evidence;
- a claim, the evidence list, or any text mentions an evidence id that doesn't exist;
- a root-cause report's main claims rest only on failed tool calls (errors aren't evidence of
  a cause, only of a failed look).
"""

from __future__ import annotations

from collections.abc import Container, Mapping

from pagerbrain.agent.schemas import EVIDENCE_ID, Report


def validate_report(report: Report, evidence_ok: Mapping[str, bool]) -> list[str]:
    """Problems with `report`'s citations; empty when it is acceptable."""
    if report.generated_by == "fallback":
        return _unknown_ids(report, evidence_ok)
    problems: list[str] = []
    for where, claim in report.claims():
        if not claim.evidence:
            problems.append(f"{where}: cites no evidence")
    problems += _unknown_ids(report, evidence_ok)
    if report.verdict == "root_cause" and report.root_cause:
        main = [report.root_cause.description, *report.causal_chain]
        cited = {e for claim in main for e in claim.evidence if e in evidence_ok}
        if cited and not any(evidence_ok[e] for e in cited):
            problems.append("root cause: cites only failed tool calls")
        if not report.evidence:
            problems.append("evidence: list the evidence the conclusion rests on")
    return problems


def _unknown_ids(report: Report, known: Container[str]) -> list[str]:
    problems = []
    for where, claim in report.claims():
        cited = set(claim.evidence) | set(EVIDENCE_ID.findall(claim.text))
        missing = sorted(e for e in cited if e not in known)
        if missing:
            problems.append(f"{where}: unknown evidence {', '.join(missing)}")
    for ref in report.evidence:
        if ref.id not in known:
            problems.append(f"evidence: unknown id {ref.id}")
    for name in ("suggested_fix", "if_fix_fails"):
        text = getattr(report, name) or ""
        missing = sorted(e for e in set(EVIDENCE_ID.findall(text)) if e not in known)
        if missing:
            problems.append(f"{name}: unknown evidence {', '.join(missing)}")
    return problems
