"""What flows through an investigation: the alert, the model's structured steps, the report.

Everything the model writes is one of these schemas, validated on arrival. The report makes
"evidence or it didn't happen" structural: each statement is a `Claim` that carries the ids of
the evidence behind it, and the citation validator (validator.py) checks them.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

EVIDENCE_ID = re.compile(r"\bE\d+\b")


class Category(StrEnum):
    """What kind of thing broke (the grader compares this)."""

    CODE_CHANGE = "code_change"
    CONFIG = "config"
    DATABASE = "database"
    QUEUE = "queue"
    WORKER = "worker"
    STORAGE = "storage"
    NETWORK = "network"
    CAPACITY = "capacity"
    DATA = "data"
    DEPENDENCY = "dependency"
    SECURITY = "security"
    # Deliberately stopped, a clean shutdown, a maintenance window: not a fault in the system.
    MAINTENANCE = "maintenance"
    UNKNOWN = "unknown"


class Component(StrEnum):
    """Where it broke."""

    API = "api"
    WORKER = "worker"
    DATABASE = "database"
    QUEUE = "queue"
    STORAGE = "storage"
    CDN = "cdn"
    CRON = "cron"
    WEBHOOKS = "webhooks"
    PLAYER = "player"
    AUTH = "auth"
    UNKNOWN = "unknown"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Alert(_Strict):
    """What woke us: from the watcher (Phase 7), a scenario (Phase 5) or a person."""

    title: str = Field(min_length=3, max_length=200)
    details: str = Field(default="", max_length=4000)
    fired_at: datetime | None = None
    source: str = Field(default="manual", max_length=50)


# --- The model's steps ----------------------------------------------------------------------


class Triage(_Strict):
    symptom: str = Field(max_length=300)
    blast_radius: Literal[
        "uploads", "processing", "playback", "api", "webhooks", "everything", "unknown"
    ]
    started_at: str | None = Field(default=None, max_length=60, description="best guess, ISO 8601")
    severity: Literal["low", "medium", "high", "critical"]
    notes: str = Field(default="", max_length=600)


class Hypothesis(_Strict):
    id: str = Field(pattern=r"^H\d+$")
    cause: str = Field(max_length=300)
    category: Category
    component: Component
    status: Literal["open", "supported", "ruled_out"] = "open"
    rank: int = Field(ge=1, le=20)
    test: str = Field(default="", max_length=300, description="what would confirm or rule it out")
    # What kind of change it blames: both kinds must be tested before a conclusion.
    angle: Literal["config_change", "dependency", "other"] = "other"
    evidence: list[str] = Field(default_factory=list, description="evidence for it")
    against: list[str] = Field(default_factory=list, description="evidence against it")

    @property
    def tested(self) -> bool:
        """Settled either way, with evidence to show for it."""
        return self.status != "open" and bool(self.evidence or self.against)

    @field_validator("angle", mode="before")
    @classmethod
    def _known_angle(cls, value: object) -> object:
        return value if value in ("config_change", "dependency") else "other"

    @field_validator("category", "component", mode="before")
    @classmethod
    def _lenient(cls, value: object, info: ValidationInfo) -> object:
        """A hypothesis is a working guess: an off-list kind becomes `unknown` rather than
        failing the step. (The report's root cause stays strict: the grader compares it.)"""
        enum = Category if info.field_name == "category" else Component
        text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        return text if text in {e.value for e in enum} else "unknown"

    @field_validator("evidence", "against")
    @classmethod
    def _ids(cls, value: list[str]) -> list[str]:
        return [v for v in value if EVIDENCE_ID.fullmatch(v)]


class Hypotheses(_Strict):
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=6)


class Action(_Strict):
    tool: str = Field(max_length=40)
    args: dict[str, Any] = Field(default_factory=dict)
    purpose: str = Field(default="", max_length=300)
    hypothesis: str | None = Field(default=None, max_length=10)


class Decision(_Strict):
    """One turn of the evidence loop: what the new evidence showed, the re-ranked hypotheses,
    and the next tool call (or `conclude`)."""

    notes: dict[str, str] = Field(default_factory=dict)
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=8)
    thought: str = Field(max_length=600)
    action: Action | None = None
    conclude: bool = False


class VerifyPlan(_Strict):
    hypothesis: str = Field(max_length=10)
    contradiction: str = Field(max_length=300, description="what would prove it wrong")
    action: Action | None = None


class VerifyVerdict(_Strict):
    notes: dict[str, str] = Field(default_factory=dict)
    contradicts: bool
    explanation: str = Field(max_length=600)


# --- The report -----------------------------------------------------------------------------


class Claim(_Strict):
    text: str = Field(min_length=3, max_length=700)
    evidence: list[str] = Field(default_factory=list)


class EvidenceRef(_Strict):
    id: str
    why: str = Field(max_length=300)


class RootCause(_Strict):
    category: Category
    component: Component
    description: Claim


class Report(_Strict):
    # all_clear: the evidence shows the system healthy and the alert's condition absent.
    verdict: Literal["root_cause", "abstain", "all_clear"]
    summary: Claim
    impact: Claim
    started_at: Claim | None = None
    root_cause: RootCause | None = None
    causal_chain: list[Claim] = Field(default_factory=list, max_length=10)
    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=20)
    ruled_out: list[Claim] = Field(default_factory=list, max_length=10)
    known_facts: list[Claim] = Field(default_factory=list, max_length=15)
    confidence: float = Field(ge=0, le=1)
    suggested_fix: str | None = Field(default=None, max_length=1500)
    if_fix_fails: str | None = Field(default=None, max_length=800)
    generated_by: Literal["model", "fallback"] = "model"
    stop_reason: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> Report:
        if self.verdict == "root_cause" and (
            self.root_cause is None or not self.causal_chain or not self.suggested_fix
        ):
            raise ValueError(
                "a root_cause verdict needs root_cause, causal_chain and suggested_fix"
            )
        return self

    def claims(self) -> list[tuple[str, Claim]]:
        """Every claim with where it sits in the report (for the validator)."""
        found: list[tuple[str, Claim]] = [("summary", self.summary), ("impact", self.impact)]
        if self.started_at:
            found.append(("started_at", self.started_at))
        if self.root_cause:
            found.append(("root_cause.description", self.root_cause.description))
        for name in ("causal_chain", "ruled_out", "known_facts"):
            found += [(f"{name}[{i}]", c) for i, c in enumerate(getattr(self, name))]
        return found
