"""Grading a report against a scenario's answer key.

Two graders, and the final outcome is the stricter of them:

- Deterministic: verdict, root-cause category and component, required facts (regular
  expressions over what the report says), forbidden claims, and valid citations.
- An LLM judge with a written rubric (judge.py), ideally a different model from the agent.

Outcomes: correct, partial, wrong, abstained.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Literal

from pagerbrain.agent.schemas import Report
from pagerbrain.agent.validator import validate_report
from pagerbrain.evals.scenarios import AnswerKey

Outcome = Literal["correct", "partial", "wrong", "abstained"]
_RANK: dict[str, int] = {"wrong": 0, "partial": 1, "correct": 2}


@dataclass
class Grade:
    outcome: Outcome
    verdict_ok: bool
    category_ok: bool
    component_ok: bool
    facts_found: list[str] = field(default_factory=list)
    facts_missing: list[str] = field(default_factory=list)
    forbidden_hits: list[str] = field(default_factory=list)
    citation_problems: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        return asdict(self)


def report_text(report: Report) -> str:
    """Everything the report asserts, as one string (what the facts are searched in)."""
    parts = [claim.text for _, claim in report.claims()]
    parts += [report.suggested_fix or "", report.if_fix_fails or ""]
    return "\n".join(parts)


def _conclusion(report: Report) -> str:
    parts = [report.summary.text]
    if report.root_cause:
        parts.append(report.root_cause.description.text)
    parts += [c.text for c in report.causal_chain]
    return "\n".join(parts)


def _search(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def facts_needed(total: int) -> int:
    """Of the required facts: all of one or two; one may be missing from three or more."""
    return total if total <= 2 else total - 1


def grade(report: Report, key: AnswerKey, evidence_ok: Mapping[str, bool]) -> Grade:
    """`evidence_ok`: every evidence id the report could cite, and whether that call worked."""
    citation_problems = validate_report(report, evidence_ok)
    text = report_text(report)
    found = [f.name for f in key.facts if _search(f.pattern, text)]
    missing = [f.name for f in key.facts if f.required and f.name not in found]
    hits = [
        f.name
        for f in key.forbidden
        if _search(
            f.pattern,
            _conclusion(report) if f.where == "conclusion" else report.suggested_fix or "",
        )
    ]
    cause = report.root_cause
    category_ok = cause is not None and cause.category in key.categories
    category_partial = cause is not None and cause.category in key.partial_categories
    component_ok = cause is not None and cause.component in key.components
    verdict_ok = report.verdict == key.verdict
    base = Grade(
        outcome="wrong",
        verdict_ok=verdict_ok,
        category_ok=category_ok,
        component_ok=component_ok,
        facts_found=found,
        facts_missing=missing,
        forbidden_hits=hits,
        citation_problems=citation_problems,
    )
    base.outcome, base.reasons = _decide(report, key, base, category_partial)
    return base


def _decide(
    report: Report, key: AnswerKey, g: Grade, category_partial: bool
) -> tuple[Outcome, list[str]]:
    if report.verdict == "abstain" and key.verdict != "abstain":
        return "abstained", ["the report abstained"]
    if key.verdict == "all_clear":
        if report.verdict == "all_clear":
            return "correct", ["all clear, as expected"]
        return "wrong", ["claimed a root cause where there was no fault"]
    if report.verdict == "all_clear":
        return "wrong", ["said all clear during a real fault"]
    reasons = []
    if g.forbidden_hits:
        return "wrong", [f"forbidden claim: {', '.join(g.forbidden_hits)}"]
    required = sum(f.required for f in key.facts)
    enough = required - len(g.facts_missing) >= facts_needed(required)
    if not g.category_ok:
        reasons.append("category " + ("close" if category_partial else "wrong"))
    if not g.component_ok:
        reasons.append("component wrong")
    if not enough:
        reasons.append(f"missing facts: {', '.join(g.facts_missing)}")
    if g.citation_problems:
        reasons.append(f"{len(g.citation_problems)} citation problem(s)")
    if g.category_ok and g.component_ok and enough and not g.citation_problems:
        return "correct", ["category, component and facts all match"]
    if (g.category_ok or category_partial or g.component_ok) and g.facts_found:
        return "partial", reasons
    return "wrong", reasons


def combine(deterministic: Outcome, judge: Outcome | None) -> Outcome:
    """The stricter of the two. An abstention stays an abstention."""
    if deterministic == "abstained" or judge is None:
        return deterministic
    if judge == "abstained":
        return "wrong" if deterministic == "wrong" else "partial"
    return deterministic if _RANK[deterministic] <= _RANK[judge] else judge
