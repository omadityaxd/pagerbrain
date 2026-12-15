from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import httpx
from psycopg import sql as pgsql

from pagerbrain.tools import ToolError
from pagerbrain.tools.db import QueryResult, ReaderDatabase
from pagerbrain.tools.health import HealthArgs, HealthTool


class FakeDatabase(ReaderDatabase):
    """Answers by the view a query reads; a view mapped to an exception raises it."""

    def __init__(self, answers: Mapping[str, QueryResult | Exception]) -> None:
        super().__init__(None)
        self.answers = answers

    def query(
        self,
        sql: str | pgsql.SQL | pgsql.Composed,
        params: Sequence[Any] | None = None,
        max_rows: int = 50,
    ) -> QueryResult:
        if "sum(connections)" in str(sql):
            view = "pressure"
            return self._answer(view)
        for view, answer in self.answers.items():
            if f"oncall.{view}" in str(sql):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return QueryResult([], [], truncated=False)

    def _answer(self, view: str) -> QueryResult:
        answer = self.answers.get(view, QueryResult([], [], truncated=False))
        if isinstance(answer, Exception):
            raise answer
        return answer


HEALTHY = {
    "health_now": QueryResult(
        ["queued_jobs", "worker_seen_age_s", "last_cleanup_at"], [(0, 4, None)], truncated=False
    ),
    "connections": QueryResult(["application", "n"], [("reelplane-worker", 3)], truncated=False),
    "pressure": QueryResult(["used", "max", "waiting"], [(9, 100, 0)], truncated=False),
    "logs": QueryResult(["service", "age", "a", "b"], [("api", 3, 40, 38)], truncated=False),
    "metrics_requests_5m": QueryResult(
        ["route", "requests", "status_5xx"], [("/v1/videos", 10, 2)], truncated=False
    ),
    "videos": QueryResult(["id", "playback_prefix"], [("vid-1", "v/clip")], truncated=False),
}


def http(storage_status: int = 200) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200, text='{"ok":true}')
        if request.method == "HEAD" and request.url.path == "/reelplane/v/clip/master.m3u8":
            return httpx.Response(storage_status)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


def run(db: FakeDatabase, client: httpx.Client) -> str:
    tool = HealthTool(db, "http://api.test/", "http://storage.test/reelplane/", client)
    return tool.run(HealthArgs())


def test_a_healthy_snapshot_has_every_section() -> None:
    out = run(FakeDatabase(HEALTHY), http())

    assert "## Queue, worker, cleanup, webhooks\nqueued_jobs: 0\nworker_seen_age_s: 4" in out
    assert "last_cleanup_at: never/none" in out
    assert "reelplane-worker | 3" in out
    assert "/v1/videos | 10 | 2" in out
    assert "api 3 s ago (40 in the last 5 min, 38 in the 5 before). Entries are arriving." in out
    assert "GET http://api.test/v1/health -> 200" in out
    assert (
        "HEAD http://storage.test/reelplane/v/clip/master.m3u8 (playlist of video vid-1) -> 200"
    ) in out
    assert out.rstrip().endswith("reachable")


def test_a_failing_check_is_a_finding_and_the_others_still_run() -> None:
    answers: dict[str, QueryResult | Exception] = {
        **HEALTHY,
        "health_now": ToolError("database unreachable: timeout"),
    }

    out = run(FakeDatabase(answers), http(storage_status=403))

    assert "## Queue, worker, cleanup, webhooks\nCHECK FAILED: database unreachable" in out
    assert "-> 403" in out
    assert "PROBLEM" in out
    assert "GET http://api.test/v1/health -> 200" in out


def test_an_unreachable_api_is_reported() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    out = run(FakeDatabase(HEALTHY), httpx.Client(transport=httpx.MockTransport(refuse)))

    assert "## API /v1/health\nCHECK FAILED: ConnectError: connection refused" in out


def test_empty_data_is_said_plainly() -> None:
    out = run(FakeDatabase({}), http())

    assert "(no row)" in out
    assert "No API requests logged in the last 15 minutes." in out
    assert "No published video to probe storage with." in out
