"""The database tools against a real Reelplane schema, as the real `oncall_reader` role.

These check the first safety layer, the database itself: even a query that gets past the
guard (here, sent straight to the connection) can't write or read outside `oncall`.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from pagerbrain.tools import EvidenceLedger, Toolbox, ToolError
from pagerbrain.tools.db import ReaderDatabase
from pagerbrain.tools.logs import LogsArgs, LogsTool
from pagerbrain.tools.metrics import MetricsArgs, MetricsTool
from pagerbrain.tools.sql import SqlArgs, SqlTool
from tests.conftest import JOB_ID, VIDEO_ID

pytestmark = pytest.mark.integration


# --- Writes are impossible, even past the guard ---------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "insert into oncall.logs (ts, level, service, message) values (now(), 'info', 'x', 'y')",
        "update oncall.videos set title = 'pwned'",
        "delete from oncall.videos",
        "create table oncall.stolen (x int)",
        "select reelplane.write_logs('[]'::jsonb)",
        "set transaction read write",
    ],
)
def test_writes_fail_in_the_database_itself(reader_db: ReaderDatabase, statement: str) -> None:
    with pytest.raises(ToolError, match="database error"):
        reader_db.query(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "select * from reelplane.api_keys",
        "select * from reelplane.videos",
        "select * from reelplane.logs",
        "select * from pg_authid",
    ],
)
def test_forbidden_tables_fail_in_the_database_itself(
    reader_db: ReaderDatabase, statement: str
) -> None:
    with pytest.raises(ToolError, match="permission denied"):
        reader_db.query(statement)


def test_the_session_is_read_only_with_a_timeout(reader_db: ReaderDatabase) -> None:
    result = reader_db.query(
        "select current_user, current_setting('transaction_read_only'),"
        " current_setting('statement_timeout'), current_setting('search_path')"
    )

    assert result.rows == [("oncall_reader", "on", "5s", "oncall")]


def test_slow_queries_are_cancelled(reader_db: ReaderDatabase) -> None:
    with pytest.raises(ToolError, match="cancelled after 5 s"):
        reader_db.query("select count(*) from generate_series(1, 1e12)")


def test_an_unconfigured_database_says_so() -> None:
    with pytest.raises(ToolError, match="REELPLANE_READER_DATABASE_URL is not set"):
        ReaderDatabase(None).query("select 1")


def test_a_bad_password_is_reported_without_the_url(reader_url: str) -> None:
    wrong = ReaderDatabase(SecretStr(reader_url.replace("oncall_reader:", "oncall_reader:x", 1)))

    with pytest.raises(ToolError, match="database unreachable") as raised:
        wrong.query("select 1")
    assert reader_url.split("@")[0].split(":")[-1] not in str(raised.value)


# --- sql ------------------------------------------------------------------------------------


def test_sql_returns_a_table(reader_db: ReaderDatabase) -> None:
    out = SqlTool(reader_db).run(SqlArgs(query="select id, status from oncall.videos"))

    assert out == f"id | status\n{VIDEO_ID} | ready\n(1 row)"


def test_sql_caps_rows(reader_db: ReaderDatabase) -> None:
    out = SqlTool(reader_db).run(
        SqlArgs(query="select g from generate_series(1, 500) as g", max_rows=3)
    )

    assert out.splitlines()[1:4] == ["1", "2", "3"]
    assert out.endswith("(3 rows (more rows exist; narrow the query))")


def test_sql_guard_refuses_before_the_database(reader_db: ReaderDatabase) -> None:
    with pytest.raises(ToolError, match="outside the oncall schema"):
        SqlTool(reader_db).run(SqlArgs(query="select * from reelplane.api_keys"))


def test_describe_schema_lists_the_views(reader_db: ReaderDatabase) -> None:
    schema = SqlTool(reader_db).describe_schema()

    assert "oncall.logs: id, ts, received_at, level, service, message" in schema
    assert "oncall.health_now:" in schema
    assert "api_keys:" not in schema


def test_describe_schema_without_a_database_explains() -> None:
    assert SqlTool(ReaderDatabase(None)).describe_schema().startswith("(schema unavailable:")


# --- logs -----------------------------------------------------------------------------------


def test_logs_summarise_then_list_newest_first(reader_db: ReaderDatabase) -> None:
    out = LogsTool(reader_db).run(LogsArgs(minutes=10))

    telemetry, summary, entries = out.split("\n\n")
    assert telemetry.startswith("Telemetry: newest log entries: api ")
    assert telemetry.endswith("Entries are arriving.")
    entries = entries.removeprefix("Newest ")
    assert summary.splitlines()[2].startswith("error | worker | transcode failed | 2 |")
    lines = entries.splitlines()
    assert lines[0] == "4 entries:"
    assert "WARN  api: upload rejected" in lines[1]
    assert "[request=req-bbbbbbbb]" in lines[1]
    assert f"[video={VIDEO_ID} job={JOB_ID}]" in lines[2]
    assert "old failure" not in out


@pytest.mark.parametrize(
    ("args", "expected_count"),
    [
        ({"min_level": "error"}, 2),
        ({"service": "api"}, 2),
        ({"request_id": "req-aaaaaaaa"}, 1),
        ({"video_id": VIDEO_ID}, 2),
        ({"job_id": JOB_ID, "min_level": "warn"}, 2),
        ({"contains": "FFMPEG exit"}, 2),
        ({"minutes": 240, "contains": "100%"}, 1),
        ({"contains": "100_"}, 0),
        ({"limit": 1}, 1),
    ],
)
def test_logs_filters(
    reader_db: ReaderDatabase, args: dict[str, object], expected_count: int
) -> None:
    out = LogsTool(reader_db).run(LogsArgs.model_validate({"minutes": 10, **args}))

    if expected_count == 0:
        assert "\n\nNo log entries match" in out
    else:
        assert f"\n\nNewest {expected_count} entries:" in out


# --- metrics --------------------------------------------------------------------------------


@pytest.mark.parametrize("metric", ["uploads", "jobs", "playback", "requests"])
def test_metrics_return_5_minute_windows(reader_db: ReaderDatabase, metric: str) -> None:
    out = MetricsTool(reader_db).run(MetricsArgs.model_validate({"metric": metric, "minutes": 30}))

    assert f"\n\n{metric}, last 30 min, 5-minute windows:\nbucket | " in out


def test_metrics_filter_requests_by_route(reader_db: ReaderDatabase) -> None:
    out = MetricsTool(reader_db).run(
        MetricsArgs(metric="requests", minutes=30, route="/no/such/route")
    )

    assert out.endswith("\n\nNo requests data in the last 30 min.")
    one = MetricsTool(reader_db).run(MetricsArgs(metric="requests", minutes=30, route="/v1/health"))
    assert "| api | /v1/health | 1 | 0 | 0 | 0 | 12 | 12" in one


def test_dynamic_sql_is_composed_not_formatted(reader_db: ReaderDatabase) -> None:
    # The values go as parameters; a quote in one is data, not SQL.
    out = LogsTool(reader_db).run(LogsArgs(minutes=10, contains="x' or '1'='1"))

    assert "\n\nNo log entries match" in out


# --- the toolbox: redaction and evidence end to end -----------------------------------------


def test_tool_output_is_redacted_before_anyone_sees_it(reader_db: ReaderDatabase) -> None:
    box = Toolbox([LogsTool(reader_db), SqlTool(reader_db)], EvidenceLedger())

    logs = box.call("logs", {"minutes": 10, "min_level": "warn"})
    refused = box.call("sql", {"query": "delete from oncall.videos"})

    assert logs.id == "E1" and logs.ok
    for leaked in ("ops@example.com", "hunter2-very-secret", "203.0.113.9"):
        assert leaked not in logs.content
    assert "[REDACTED:email]" in logs.content
    assert "[REDACTED:secret]" in logs.content
    assert "[REDACTED:ip]" in logs.content
    assert refused.id == "E2" and not refused.ok
    assert refused.content.startswith("refused: only SELECT")


def test_an_empty_log_search_says_where_the_newest_match_is(reader_db: ReaderDatabase) -> None:
    out = LogsTool(reader_db).run(LogsArgs(minutes=1, service="cron"))
    none = LogsTool(reader_db).run(LogsArgs(minutes=1, contains="no such text anywhere"))

    assert "The newest entry matching these filters (any time) is at 20" in out
    assert none.endswith("No entry matches these filters at any time.")


def test_an_unknown_column_error_lists_the_real_columns(reader_db: ReaderDatabase) -> None:
    with pytest.raises(ToolError) as raised:
        SqlTool(reader_db).run(SqlArgs(query="select claimed_at from oncall.jobs"))

    message = str(raised.value)
    assert 'column "claimed_at" does not exist' in message
    assert "oncall.jobs columns: id, video_id" in message


def test_an_unknown_view_error_lists_the_views(reader_db: ReaderDatabase) -> None:
    with pytest.raises(ToolError, match="Readable views: projects, videos"):
        SqlTool(reader_db).run(SqlArgs(query="select * from oncall.nope"))


# --- database pressure, without other sessions' queries --------------------------------------


def test_session_catalogs_are_refused_with_a_pointer_to_the_safe_view(
    reader_db: ReaderDatabase,
) -> None:
    with pytest.raises(ToolError, match=r"oncall\.connections"):
        SqlTool(reader_db).run(SqlArgs(query="select * from pg_stat_activity"))


def test_the_connections_view_shows_pressure_but_no_query_text(reader_db: ReaderDatabase) -> None:
    columns = reader_db.query("select * from oncall.connections").columns

    assert {"state", "connections", "waiting_on_lock", "oldest_transaction_age_s"} <= set(columns)
    assert not {"query", "usename", "client_addr"} & set(columns)


def test_the_baselines_logs_have_no_telemetry_line(reader_db: ReaderDatabase) -> None:
    out = LogsTool(reader_db, telemetry=False).run(LogsArgs(minutes=10))

    assert "Telemetry" not in out
