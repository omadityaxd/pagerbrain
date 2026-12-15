"""Scenarios: one folder each under chaos/scenarios.

    scenario.toml   what happens, the alert it raises, the traffic it needs, when the
                    symptom is visible, and the answer key
    inject.py       def run(faults): breaks something (from outside Reelplane)
    revert.py       def run(faults): puts it back

The answer key is for the grader only: nothing in it is ever shown to the agent.
"""

from __future__ import annotations

import importlib.util
import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pagerbrain.agent.schemas import Alert, Category, Component

if TYPE_CHECKING:
    from pagerbrain.lab.faults import Faults


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fact(_Strict):
    """Something a correct report must say, as a case-insensitive regular expression."""

    name: str
    pattern: str
    # False: recorded when found, but a report that leaves it out can still be correct.
    required: bool = True

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, value: str) -> str:
        re.compile(value)
        return value


class Forbidden(Fact):
    """Something a report must not claim. `where`: the conclusion, or the suggested fix."""

    where: Literal["conclusion", "fix"] = "conclusion"


class AnswerKey(_Strict):
    verdict: Literal["root_cause", "abstain", "all_clear"] = "root_cause"
    cause: str = Field(description="The true root cause, in words (for the judge).")
    categories: list[Category] = Field(default_factory=list)
    partial_categories: list[Category] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    forbidden: list[Forbidden] = Field(default_factory=list)
    fixes: list[str] = Field(default_factory=list)


class TrafficPlan(_Strict):
    warmup_uploads: int = Field(default=2, ge=0, le=10)
    browse_every_s: float = Field(default=4.0, gt=0)
    # Uploads while the fault is active (None: none).
    upload_every_s: float | None = 30.0
    upload_title: str = "lab clip"
    # Seconds with no traffic right after the injection (lets idle connections close, etc.).
    quiet_after_inject_s: float = Field(default=0.0, ge=0)


class Ready(_Strict):
    """When the symptom is visible: a query (as lab_admin) returning one boolean."""

    sql: str = "select true"
    min_wait_s: float = Field(default=0.0, ge=0)
    timeout_s: float = Field(default=300.0, gt=0)


class Scenario(_Strict):
    name: str
    title: str
    description: str
    tags: list[str] = Field(default_factory=list)
    # Never used while changing the agent: run only for a final evaluation (docs/EVALS.md).
    holdout: bool = False
    alert: Alert
    traffic: TrafficPlan = TrafficPlan()
    ready: Ready = Ready()
    answer: AnswerKey
    folder: Path

    def script(self, which: Literal["inject", "revert"]) -> Callable[[Faults], None]:
        path = self.folder / f"{which}.py"
        spec = importlib.util.spec_from_file_location(f"scenario_{self.name}_{which}", path)
        if spec is None or spec.loader is None:
            raise FileNotFoundError(path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        run: Callable[[Faults], None] = module.run
        return run


def load_scenario(folder: Path) -> Scenario:
    data = tomllib.loads((folder / "scenario.toml").read_text(encoding="utf-8"))
    for script in ("inject.py", "revert.py"):
        if not (folder / script).is_file():
            raise FileNotFoundError(folder / script)
    return Scenario.model_validate({"name": folder.name, "folder": folder, **data})


def load_scenarios(
    root: Path, names: list[str] | None = None, *, holdout: bool = False
) -> list[Scenario]:
    """The tuning scenarios (sorted), or the held-out ones, or just `names` in the given order.
    Naming a held-out scenario without asking for the held-out set is an error."""
    if not names:
        found = [load_scenario(p.parent) for p in sorted(root.glob("*/scenario.toml"))]
        return [s for s in found if s.holdout == holdout]
    chosen = [load_scenario(root / name) for name in names]
    wrong = [s.name for s in chosen if s.holdout != holdout]
    if wrong:
        kind = "not held out" if holdout else "held out: for the final evaluation only"
        raise ValueError(f"{', '.join(wrong)}: {kind}")
    return chosen
