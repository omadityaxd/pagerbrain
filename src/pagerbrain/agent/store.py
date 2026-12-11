"""The agent's own database: LangGraph checkpoints and the daily token count.

Everything lives in the `pagerbrain` schema: locally a database on the lab's Postgres, in
production a separate schema in Reelplane's Supabase database. Tables are created on first use
(LangGraph's checkpointer runs its own migrations).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from pagerbrain.agent.budget import PostgresDailyUsage

SCHEMA = "pagerbrain"
_TABLES = """
create schema if not exists pagerbrain;
create table if not exists pagerbrain.llm_usage (
  day    date primary key,
  tokens bigint not null default 0 check (tokens >= 0)
);
"""


@dataclass(frozen=True, slots=True)
class AgentDatabase:
    checkpointer: PostgresSaver
    daily: PostgresDailyUsage


@contextmanager
def open_agent_database(url: str) -> Iterator[AgentDatabase]:
    """Connections to the agent's database, with its tables in place."""
    options = f"-c search_path={SCHEMA}"
    with (
        psycopg.connect(url, autocommit=True) as plain,
        psycopg.connect(
            url, autocommit=True, prepare_threshold=0, row_factory=dict_row, options=options
        ) as saver_conn,
    ):
        plain.execute(_TABLES)
        saver = PostgresSaver(saver_conn)
        saver.setup()
        yield AgentDatabase(saver, PostgresDailyUsage(plain))


def checkpoint_tables(url: str) -> list[str]:
    """The checkpointer's tables (for `doctor` and tests)."""
    with psycopg.connect(url) as conn:
        rows: list[Any] = conn.execute(
            "select tablename from pg_tables where schemaname = %s order by 1", [SCHEMA]
        ).fetchall()
    return [r[0] for r in rows]
