"""The agent's read-only tools, and the toolbox that runs them (see base.py)."""

from __future__ import annotations

from typing import Any

from pagerbrain.config import Settings
from pagerbrain.tools.base import Tool, Toolbox, ToolError
from pagerbrain.tools.db import ReaderDatabase
from pagerbrain.tools.docs import DocsTool, load_corpus
from pagerbrain.tools.evidence import Evidence, EvidenceLedger
from pagerbrain.tools.git import GitTool
from pagerbrain.tools.health import HealthTool
from pagerbrain.tools.logs import LogsTool
from pagerbrain.tools.metrics import MetricsTool
from pagerbrain.tools.sql import SqlTool

__all__ = [
    "Evidence",
    "EvidenceLedger",
    "Tool",
    "ToolError",
    "Toolbox",
    "build_toolbox",
    "build_tools",
]


def build_tools(settings: Settings) -> list[Tool[Any]]:
    """All six tools, wired from settings."""
    db = ReaderDatabase(settings.reelplane_reader_database_url)
    return [
        SqlTool(db),
        LogsTool(db),
        MetricsTool(db),
        HealthTool(db, settings.reelplane_api_url, settings.reelplane_storage_public_url),
        GitTool(settings.reelplane_dir),
        DocsTool(load_corpus(settings.reelplane_dir)),
    ]


def build_toolbox(settings: Settings, ledger: EvidenceLedger | None = None) -> Toolbox:
    """All six tools, recording into `ledger` (a new one if omitted)."""
    return Toolbox(build_tools(settings), ledger)
