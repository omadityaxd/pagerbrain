from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from pagerbrain.config import Settings
from pagerbrain.tools import build_baseline_tools, build_toolbox
from pagerbrain.tools.db import connection_kwargs
from pagerbrain.tools.logs import LogsArgs


def test_the_toolbox_has_all_seven_tools(make_settings: Callable[..., Settings]) -> None:
    box = build_toolbox(make_settings(reelplane_dir=Path("/nonexistent")))

    assert box.names == ["sql", "logs", "metrics", "health", "config", "git", "docs"]
    unconfigured = box.call("sql", {"query": "select 1"})
    assert not unconfigured.ok
    assert "REELPLANE_READER_DATABASE_URL is not set" in unconfigured.content


def test_the_baseline_keeps_its_plain_log_tool(make_settings: Callable[..., Settings]) -> None:
    (logs,) = build_baseline_tools(make_settings())

    assert logs.name == "logs"
    assert not logs._telemetry  # type: ignore[attr-defined]


def test_local_databases_connect_as_given() -> None:
    kwargs = connection_kwargs("postgresql://u:p@localhost:54320/x")

    assert "sslmode" not in kwargs
    assert "default_transaction_read_only=on" in kwargs["options"]
    assert "statement_timeout=5000" in kwargs["options"]


def test_supabase_is_reached_over_verified_tls_with_its_ca() -> None:
    kwargs = connection_kwargs("postgresql://u:p@aws-0-eu.pooler.supabase.com:5432/postgres")

    assert kwargs["sslmode"] == "verify-full"
    assert Path(kwargs["sslrootcert"]).name == "supabase-ca.pem"
    assert Path(kwargs["sslrootcert"]).is_file()


def test_other_remote_databases_use_the_system_cas() -> None:
    kwargs = connection_kwargs("postgresql://u:p@db.example.com/x")

    assert (kwargs["sslmode"], kwargs["sslrootcert"]) == ("verify-full", "system")


def test_logs_need_a_timezone_on_until() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        LogsArgs(until="2026-12-10T16:00:00")
