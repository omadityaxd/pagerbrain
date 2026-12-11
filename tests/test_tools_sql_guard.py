"""The SELECT-only guard: the second layer in front of the read-only database role."""

from __future__ import annotations

import pytest

from pagerbrain.tools import ToolError
from pagerbrain.tools.sql_guard import MAX_QUERY_CHARS, check_select


@pytest.mark.parametrize(
    "query",
    [
        "select * from oncall.videos limit 5",
        "SELECT status, count(*) FROM videos GROUP BY 1",
        "with recent as (select * from oncall.jobs) select count(*) from recent",
        "select id from oncall.videos union all select id from oncall.jobs",
        "select * from pg_indexes where schemaname = 'reelplane'",
        "select * from pg_catalog.pg_stat_user_tables",
        "select g from generate_series(1, 3) as g",
        "select now() - max(ts) from oncall.logs where level = 'error'",
        "select v.id, j.attempts from oncall.videos v join oncall.jobs j on j.video_id = v.id",
        "select 1;",
    ],
)
def test_reads_are_allowed(query: str) -> None:
    assert check_select(query) == query


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("insert into oncall.logs (message) values ('x')", "only SELECT"),
        ("update reelplane.videos set status = 'failed'", "only SELECT"),
        ("delete from oncall.videos", "only SELECT"),
        ("drop table reelplane.videos", "only SELECT"),
        ("truncate reelplane.logs", "only SELECT"),
        ("alter role oncall_reader set statement_timeout = 0", "only SELECT"),
        ("grant all on reelplane.api_keys to public", "only SELECT"),
        ("copy reelplane.api_keys to stdout", "only SELECT"),
        ("set statement_timeout = 0", "only SELECT"),
        ("begin", "only SELECT"),
        (
            "with gone as (delete from oncall.videos returning id) select * from gone",
            "not allowed",
        ),
        ("select * into stolen from oncall.videos", "not allowed"),
        ("select * from oncall.jobs for update", "not allowed"),
        ("select 1; delete from oncall.videos", "exactly one statement"),
        ("select 1; select 2", "exactly one statement"),
    ],
)
def test_writes_are_refused(query: str, reason: str) -> None:
    with pytest.raises(ToolError, match=reason):
        check_select(query)


@pytest.mark.parametrize(
    "query",
    [
        "select * from reelplane.api_keys",
        "select key_hash from reelplane.api_keys",
        "select * from oncall.videos v join reelplane.projects p on p.id = v.project_id",
        "select * from auth.users",
        "select * from pg_authid",
        "select * from pg_catalog.pg_shadow",
        "select usename, passwd from pg_user",
        "select * from information_schema.role_table_grants",
        "select * from other_db.oncall.videos",
        "select * from oncall.videos where id in (select project_id from reelplane.videos)",
    ],
)
def test_forbidden_tables_are_refused(query: str) -> None:
    with pytest.raises(ToolError, match="refused"):
        check_select(query)


@pytest.mark.parametrize(
    "query",
    [
        "select pg_sleep(10)",
        "select pg_read_file('/etc/passwd')",
        "select lo_import('/etc/passwd')",
        "select set_config('statement_timeout', '0', false)",
        "select pg_terminate_backend(1)",
        "select dblink('host=evil', 'select 1')",
        "select query_to_xml('select 1', true, true, '')",
        "select nextval('reelplane.jobs_id_seq')",
        "select pg_advisory_lock(1)",
    ],
)
def test_dangerous_functions_are_refused(query: str) -> None:
    with pytest.raises(ToolError, match=r"function .* is not allowed"):
        check_select(query)


def test_long_queries_are_refused() -> None:
    with pytest.raises(ToolError, match="longer than"):
        check_select("select 1 " + " " * MAX_QUERY_CHARS)


def test_unparseable_queries_are_refused() -> None:
    with pytest.raises(ToolError, match="could not parse"):
        check_select("select from where (")


def test_referenced_views_are_found_for_error_hints() -> None:
    from pagerbrain.tools.sql_guard import referenced_views

    query = "with r as (select * from oncall.jobs) select * from r join videos v on true"

    assert referenced_views(query) == {"jobs", "videos"}
    assert referenced_views("select from where (") == set()
