"""An investigation as Markdown: the report, then the timeline (for the CLI and, later, the
dashboard and the eval results)."""

from __future__ import annotations

from typing import Any

from pagerbrain.agent.run import Outcome
from pagerbrain.agent.schemas import Claim


def _claim(claim: Claim) -> str:
    cites = f" [{', '.join(claim.evidence)}]" if claim.evidence else ""
    return f"{claim.text}{cites}"


def render_report(outcome: Outcome) -> str:
    r = outcome.report
    lines = [f"# Incident report ({r.verdict}, confidence {r.confidence:.2f})", ""]
    lines += [f"**Summary:** {_claim(r.summary)}", f"**Impact:** {_claim(r.impact)}"]
    if r.started_at:
        lines.append(f"**Started:** {_claim(r.started_at)}")
    if r.root_cause:
        rc = r.root_cause
        lines.append(f"**Root cause ({rc.category}, {rc.component}):** {_claim(rc.description)}")
    for title, claims in (
        ("Causal chain", r.causal_chain),
        ("Ruled out", r.ruled_out),
        ("Known facts", r.known_facts),
    ):
        if claims:
            lines += ["", f"## {title}", *(f"- {_claim(c)}" for c in claims)]
    if r.evidence:
        lines += ["", "## Evidence", *(f"- {e.id}: {e.why}" for e in r.evidence)]
    if r.suggested_fix:
        lines += ["", "## Suggested fix", r.suggested_fix]
    if r.if_fix_fails:
        lines += ["", "## If the fix doesn't work", r.if_fix_fails]
    if r.stop_reason:
        lines += ["", f"_Stopped early: {r.stop_reason}_"]
    return "\n".join(lines)


def timeline_line(entry: dict[str, Any]) -> str:
    """One timeline entry as one line."""
    kind = entry.get("kind")
    if kind == "tool":
        status = "ok" if entry.get("ok") else "FAILED"
        return (
            f"{entry['evidence_id']} {entry['tool']} ({status}): {entry['summary']}"
            f" -> {entry.get('result', '')}"
        )
    if kind == "llm":
        return f"model: {entry['summary']} ({entry.get('tokens', 0)} tokens)"
    return f"{kind}: {entry['summary']}"


def render_timeline(outcome: Outcome) -> str:
    lines = ["## Timeline", *(f"- {timeline_line(e)}" for e in outcome.timeline)]
    u = outcome.usage
    lines += [
        "",
        f"_{outcome.model}: {int(u.get('llm_calls', 0))} model calls, "
        f"{int(u.get('input_tokens', 0) + u.get('output_tokens', 0))} tokens, "
        f"{int(u.get('tool_calls', 0))} tool calls, {u.get('seconds', 0):.0f} s_",
    ]
    return "\n".join(lines)
