"""The offline model (LLM_PROVIDER=fake): deterministic, no network, no key.

It answers each step with a minimal valid reply: triage from the alert, one open hypothesis,
then conclude, and an honest abstain that cites the health snapshot (always E1). Useful for CI
and for checking the whole pipeline end to end without spending quota; it investigates nothing.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from pagerbrain.llm.base import Completion, Message

_REPLIES: dict[str, object] = {
    "triage": {
        "symptom": "as described in the alert",
        "blast_radius": "unknown",
        "started_at": None,
        "severity": "medium",
        "notes": "offline model: no analysis",
    },
    "hypothesize": {
        "hypotheses": [
            {
                "id": "H1",
                "cause": "unknown (offline model)",
                "category": "unknown",
                "component": "unknown",
                "rank": 1,
            }
        ]
    },
    "decide": {
        "notes": {"E1": "health snapshot (not analysed offline)"},
        "hypotheses": [
            {
                "id": "H1",
                "cause": "unknown (offline model)",
                "category": "unknown",
                "component": "unknown",
                "rank": 1,
            }
        ],
        "thought": "The offline model does not investigate.",
        "action": None,
        "conclude": True,
    },
    "verify": {"hypothesis": "H1", "contradiction": "n/a", "action": None},
    "verify_judge": {"notes": {}, "contradicts": False, "explanation": "offline"},
    "report": {
        "verdict": "abstain",
        "summary": {"text": "Offline model: no investigation was made.", "evidence": ["E1"]},
        "impact": {"text": "Unknown; see the health snapshot.", "evidence": ["E1"]},
        "known_facts": [{"text": "A health snapshot was taken.", "evidence": ["E1"]}],
        "confidence": 0.0,
    },
}


class OfflineModel:
    name = "fake/offline"

    def complete(
        self,
        messages: Sequence[Message],
        *,
        purpose: str,
        max_tokens: int = 2000,
        deadline: float | None = None,
    ) -> Completion:
        text = json.dumps(_REPLIES.get(purpose, {}))
        prompt_chars = sum(len(m.content) for m in messages)
        return Completion(text, prompt_chars // 4, len(text) // 4)
