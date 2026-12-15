"""`health`: one snapshot of everything that can be checked right now.

Each check runs on its own, and a failing check is a finding, not an error: "storage answered
403" or "API unreachable" is what an investigation needs. Checks:

- the queue, worker heartbeat, cleanup job, webhooks and storage garbage (oncall.health_now);
- database connections by application and state (oncall.connections);
- whether logs and metrics are arriving at all (telemetry.py);
- API errors in the last 15 minutes (oncall.metrics_requests_5m);
- the API's own /v1/health;
- storage: a HEAD on the newest published video's playlist (a real, public object).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import ClassVar

import httpx
from pydantic import BaseModel

from pagerbrain.tools.base import Tool, ToolError
from pagerbrain.tools.db import ReaderDatabase, format_table
from pagerbrain.tools.telemetry import telemetry_line

HTTP_TIMEOUT_S = 5.0

_ERRORS_QUERY = """
select route, sum(requests) as requests, sum(status_4xx) as status_4xx,
       sum(status_429) as status_429, sum(status_5xx) as status_5xx
  from oncall.metrics_requests_5m
 where bucket >= now() - interval '15 minutes'
 group by route
 order by sum(status_5xx) desc, sum(status_429) desc, sum(requests) desc
 limit 10
"""
_PROBE_OBJECT_QUERY = """
select id, playback_prefix
  from oncall.videos
 where status = 'ready' and playback_prefix is not null
 order by ready_at desc nulls last
 limit 1
"""


class HealthArgs(BaseModel):
    pass


class HealthTool(Tool[HealthArgs]):
    name: ClassVar[str] = "health"
    description: ClassVar[str] = (
        "Snapshot of current health: queue depth and oldest job, expired leases, dead jobs, "
        "worker heartbeat age, cleanup age, pending webhooks, storage garbage, database "
        "connections, API errors in the last 15 minutes, the API health endpoint, and storage "
        "reachability. Call it again later to see what changed. Takes no arguments."
    )
    args_model = HealthArgs

    def __init__(
        self,
        db: ReaderDatabase,
        api_url: str,
        storage_public_url: str,
        http: httpx.Client | None = None,
    ) -> None:
        self._db = db
        self._api_url = api_url.rstrip("/")
        self._storage_url = storage_public_url.rstrip("/")
        self._http = http or httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=False)

    def run(self, args: HealthArgs) -> str:
        sections: list[tuple[str, Callable[[], str]]] = [
            ("Queue, worker, cleanup, webhooks", self._health_now),
            ("Database connections", self._connections),
            ("Are logs and metrics arriving?", lambda: telemetry_line(self._db)),
            ("API requests, last 15 min (by route)", self._api_errors),
            ("API /v1/health", self._api_health),
            ("Storage", self._storage),
        ]
        out = []
        for title, check in sections:
            try:
                body = check()
            except ToolError as error:
                body = f"CHECK FAILED: {error}"
            except httpx.HTTPError as error:
                body = f"CHECK FAILED: {type(error).__name__}: {error}"
            out.append(f"## {title}\n{body}")
        return "\n\n".join(out)

    def _health_now(self) -> str:
        result = self._db.query("select * from oncall.health_now", max_rows=1)
        if not result.rows:
            return "(no row)"
        return "\n".join(
            f"{column}: {value if value is not None else 'never/none'}"
            for column, value in zip(result.columns, result.rows[0], strict=True)
        )

    def _connections(self) -> str:
        return format_table(self._db.query("select * from oncall.connections", max_rows=20))

    def _api_errors(self) -> str:
        result = self._db.query(_ERRORS_QUERY, max_rows=10)
        if not result.rows:
            return "No API requests logged in the last 15 minutes."
        return format_table(result)

    def _api_health(self) -> str:
        url = f"{self._api_url}/v1/health"
        started = time.monotonic()
        response = self._http.get(url)
        ms = int((time.monotonic() - started) * 1000)
        return f"GET {url} -> {response.status_code} in {ms} ms: {response.text[:200]}"

    def _storage(self) -> str:
        probe = self._db.query(_PROBE_OBJECT_QUERY, max_rows=1)
        if not probe.rows:
            return "No published video to probe storage with."
        video_id, prefix = probe.rows[0]
        url = f"{self._storage_url}/{prefix}/master.m3u8"
        started = time.monotonic()
        response = self._http.head(url)
        ms = int((time.monotonic() - started) * 1000)
        verdict = "reachable" if response.status_code == 200 else "PROBLEM"
        return (
            f"HEAD {url} (playlist of video {video_id}) -> {response.status_code} "
            f"in {ms} ms: {verdict}"
        )
