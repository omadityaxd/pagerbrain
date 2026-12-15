"""Silence and settings: the telemetry line and the config tool."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from pagerbrain.tools import ToolError
from pagerbrain.tools.config import RATE_LIMIT_SOURCE, ConfigArgs, ConfigTool
from pagerbrain.tools.db import QueryResult
from pagerbrain.tools.telemetry import telemetry_line
from tests.test_tools_health import FakeDatabase

KEY = "rp_pk_test"


def rows(*values: tuple[object, ...]) -> QueryResult:
    return QueryResult(["x"], list(values), truncated=False)


# --- telemetry ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("newest", "pressure", "expected"),
    [
        (rows(("api", 4, 10, 9)), rows((10, 100, 0)), "Entries are arriving."),
        (rows(("api", 4, 10, 9)), rows((85, 100, 0)), "UNRELIABLE: 85 of 100 connections"),
        (rows(("api", 4, 10, 9)), rows((10, 100, 3)), "UNRELIABLE: 3 session(s) waiting"),
        (rows(("api", 300, 0, 9)), rows((10, 100, 0)), "UNRELIABLE: no entry from any service"),
        (rows(), rows((10, 100, 0)), "UNRELIABLE: nothing is arriving"),
        (ToolError("database unreachable"), rows(), "BLIND"),
    ],
)
def test_silence_is_only_trusted_when_entries_arrive(
    newest: QueryResult | Exception, pressure: QueryResult, expected: str
) -> None:
    line = telemetry_line(FakeDatabase({"logs": newest, "pressure": pressure}))

    assert expected in line
    assert ("Entries are arriving." in line) == (expected == "Entries are arriving.")


# --- config ---------------------------------------------------------------------------------


def config(
    tmp_path: Path,
    db: FakeDatabase,
    *,
    key: str = KEY,
    limit: str = "600",
    media: int = 200,
    seen: list[httpx.Request] | None = None,
) -> str:
    source = tmp_path / RATE_LIMIT_SOURCE
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("const LIMITS = { feed: { limit: 600, window: 60 } };", encoding="utf-8")

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.method == "HEAD":
            return httpx.Response(media)
        return httpx.Response(200, headers={"ratelimit-limit": limit})

    http = httpx.Client(transport=httpx.MockTransport(handle))
    tool = ConfigTool(db, "http://api.test", "http://media.test", SecretStr(key), tmp_path, http)
    return tool.run(ConfigArgs())


def test_each_setting_is_compared_with_what_it_should_be(tmp_path: Path) -> None:
    db = FakeDatabase(
        {
            "videos": rows(("v/1",), ("v/2",)),
            "logs": rows(
                ("now", {"preset": "slow", "lease": "60s", "api_token": "s3cret"}),
                ("before", {"preset": "fast", "lease": "60s"}),
            ),
            "connections": rows((100,)),
        }
    )

    same = config(tmp_path, db)
    changed = config(tmp_path, db, limit="60", media=403)

    assert "effective: 600; default in the code: 600 (unchanged)" in same
    assert "ALLOWED" in same
    assert "CHANGED preset: fast -> slow" in same
    assert "s3cret" not in same and "api_token" not in same
    assert "effective: 60; default in the code: 600 (CHANGED: 10% of the default)" in changed
    assert "DENIED for all" in changed


def test_only_a_key_that_is_public_by_design_is_ever_sent(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    out = config(tmp_path, FakeDatabase({}), key="rp_sk_secret", seen=seen)

    assert "CHECK FAILED: no publishable key configured" in out
    assert "rp_sk_secret" not in out
    assert seen == []


def test_missing_data_is_said_plainly(tmp_path: Path) -> None:
    out = config(tmp_path, FakeDatabase({}), limit="")

    assert "not reported (HTTP 200); default in the code: 600" in out
    assert "no published video to test with" in out
    assert "no startup entry in the last 7 days" in out
