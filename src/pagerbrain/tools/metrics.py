"""`metrics`: Reelplane's precomputed 5-minute metric views, so the model never writes big
aggregation queries. Quiet windows are listed too (zeros): a sudden silence is a symptom."""

from __future__ import annotations

from typing import ClassVar, Literal

from psycopg import sql
from pydantic import BaseModel, Field

from pagerbrain.tools.base import Tool
from pagerbrain.tools.db import ReaderDatabase, format_table
from pagerbrain.tools.telemetry import telemetry_line

Metric = Literal["uploads", "jobs", "playback", "requests"]

_VIEWS: dict[Metric, sql.Identifier] = {
    "uploads": sql.Identifier("oncall", "metrics_uploads_5m"),
    "jobs": sql.Identifier("oncall", "metrics_jobs_5m"),
    "playback": sql.Identifier("oncall", "metrics_playback_5m"),
    "requests": sql.Identifier("oncall", "metrics_requests_5m"),
}
_ABOUT: dict[Metric, str] = {
    "uploads": "uploads started/completed/rejected, success rate, videos published/failed",
    "jobs": "jobs queued/claimed/retried/succeeded/dead, p50 transcode speed (x realtime), "
    "p95 job time and queue wait",
    "playback": "views, p50/p95 time to first frame (ms), rebuffers per view, player errors",
    "requests": "per API route: requests, 4xx, 429, 5xx, p50/p95 duration (ms)",
}
MAX_MINUTES = 6 * 60


class MetricsArgs(BaseModel):
    metric: Metric = Field(description="; ".join(f"{k}: {v}" for k, v in _ABOUT.items()))
    minutes: int = Field(default=60, ge=5, le=MAX_MINUTES, description="Look back this far.")
    route: str | None = Field(
        default=None, max_length=100, description="requests only: one route, e.g. /v1/feeds/latest"
    )


class MetricsTool(Tool[MetricsArgs]):
    name: ClassVar[str] = "metrics"
    description: ClassVar[str] = (
        "Read a precomputed metric in 5-minute windows, oldest first: "
        + "; ".join(f"`{k}` ({v})" for k, v in _ABOUT.items())
        + ". Compare the latest windows with earlier ones to see when something changed."
    )
    args_model = MetricsArgs

    def __init__(self, db: ReaderDatabase) -> None:
        self._db = db

    def run(self, args: MetricsArgs) -> str:
        return f"{telemetry_line(self._db)}\n\n{self._read(args)}"

    def _read(self, args: MetricsArgs) -> str:
        params: list[object] = [args.minutes]
        where: sql.Composable = sql.SQL("bucket >= now() - make_interval(mins => %s)")
        if args.metric == "requests" and args.route:
            where = sql.SQL("{} and route = %s").format(where)
            params.append(args.route)
        result = self._db.query(
            sql.SQL("select * from {} where {} order by bucket").format(_VIEWS[args.metric], where),
            params,
            max_rows=MAX_MINUTES // 5 * 4,
        )
        if not result.rows:
            return f"No {args.metric} data in the last {args.minutes} min."
        return f"{args.metric}, last {args.minutes} min, 5-minute windows:\n{format_table(result)}"
