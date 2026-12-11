from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.types.json import Jsonb
from pydantic import SecretStr

from pagerbrain.config import DEFAULT_REELPLANE_DIR, Settings
from pagerbrain.tools.db import ReaderDatabase

ENV_PREFIXES = (
    "REELPLANE_",
    "PAGERBRAIN_",
    "LLM_",
    "JUDGE_",
    "GEMINI_",
    "GROQ_",
    "ANTHROPIC_",
    "OLLAMA_",
    "GITHUB_",
    "TELEGRAM_",
)


@pytest.fixture
def make_settings(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Settings]:
    """Settings built only from the given values: no `.env`, no inherited environment."""
    for name in list(os.environ):
        if name.upper().startswith(ENV_PREFIXES):
            monkeypatch.delenv(name)

    def build(**values: Any) -> Settings:
        return Settings(_env_file=None, **values)

    return build


# ---------------------------------------------------------------------------------------------
# A throwaway Reelplane database for the tool tests (integration)
# ---------------------------------------------------------------------------------------------
# Built from Reelplane's own migrations in a fresh database on a local Postgres (Reelplane's
# docker-compose one, or CI's service container), seeded, then read as the real
# `oncall_reader` role. The role is cluster-wide and NOLOGIN by design: it gets LOGIN and a
# random password for the session only, and is put back to NOLOGIN without a password after.

ADMIN_URL_ENV = "TEST_POSTGRES_ADMIN_URL"
# CI sets this: there, a missing database or migrations is a failure, not a skip.
REQUIRE_ENV = "REQUIRE_INTEGRATION"
DEFAULT_ADMIN_URL = "postgresql://reelplane:reelplane@localhost:54320/reelplane"

PROJECT_ID = "11111111-1111-4111-8111-111111111111"
VIDEO_ID = "22222222-2222-4222-8222-222222222222"
JOB_ID = "33333333-3333-4333-8333-333333333333"


def _migrations_dir() -> Path:
    reelplane = Path(os.environ.get("REELPLANE_DIR") or DEFAULT_REELPLANE_DIR)
    return reelplane / "packages" / "db" / "migrations"


def _unavailable(reason: str) -> NoReturn:
    if os.environ.get(REQUIRE_ENV) == "1":
        pytest.fail(f"{reason} ({REQUIRE_ENV}=1)")
    pytest.skip(reason)


def _seed(conn: psycopg.Connection[Any]) -> None:
    conn.execute(
        "insert into reelplane.projects (id, name, owner_id) values (%s, 'Lab', gen_random_uuid())",
        [PROJECT_ID],
    )
    conn.execute(
        "insert into reelplane.videos (id, project_id, title, status, content_type, size_bytes,"
        " source_key, playback_prefix, ready_at)"
        " values (%s, %s, 'Clip', 'ready', 'video/mp4', 1000, 'src/clip', 'v/clip', now())",
        [VIDEO_ID, PROJECT_ID],
    )
    entries = [
        (
            "2 minutes",
            "info",
            "api",
            "request",
            "req-aaaaaaaa",
            {"route": "/v1/health", "status": 200, "duration_ms": 12},
        ),
        ("90 seconds", "error", "worker", "transcode failed", None, {"err": "ffmpeg exit 1"}),
        ("60 seconds", "error", "worker", "transcode failed", None, {"err": "ffmpeg exit 1"}),
        (
            "30 seconds",
            "warn",
            "api",
            "upload rejected for ops@example.com",
            "req-bbbbbbbb",
            {"password": "hunter2-very-secret", "ip": "203.0.113.9"},
        ),
        ("3 hours", "error", "cron", "old failure 100% done_x", None, {}),
    ]
    for ago, level, service, message, request_id, attrs in entries:
        conn.execute(
            "insert into reelplane.logs (ts, level, service, message, request_id, video_id,"
            " job_id, attrs) values (now() - %s::interval, %s, %s, %s, %s, %s, %s, %s)",
            [
                ago,
                level,
                service,
                message,
                request_id,
                VIDEO_ID if service == "worker" else None,
                JOB_ID if service == "worker" else None,
                Jsonb(attrs),
            ],
        )


@pytest.fixture(scope="session")
def reader_url() -> Iterator[str]:
    """`oncall_reader`'s URL to a fresh, migrated, seeded database; skips without Postgres."""
    admin_url = os.environ.get(ADMIN_URL_ENV, DEFAULT_ADMIN_URL)
    migrations = sorted(_migrations_dir().glob("[0-9][0-9][0-9][0-9]_*.sql"))
    if not any(m.name.startswith("0012_") for m in migrations):
        _unavailable(f"Reelplane migrations (0012+) not found in {_migrations_dir()}")
    try:
        admin = psycopg.connect(admin_url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        _unavailable(f"no Postgres at {ADMIN_URL_ENV} (default: Reelplane's docker-compose one)")
    name = f"pagerbrain_test_{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    parts = urlsplit(admin_url)
    try:
        admin.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
        with psycopg.connect(urlunsplit(parts._replace(path=f"/{name}"))) as conn:
            conn.execute("create schema if not exists reelplane")
            for migration in migrations:
                with conn.transaction():
                    conn.execute(migration.read_text(encoding="utf-8"))
            _seed(conn)
        admin.execute(
            pgsql.SQL("alter role oncall_reader login password {}").format(pgsql.Literal(password))
        )
        yield urlunsplit(
            (
                parts.scheme,
                f"oncall_reader:{password}@{parts.hostname}:{parts.port}",
                f"/{name}",
                "",
                "",
            )
        )
    finally:
        admin.execute("alter role oncall_reader nologin password null")
        admin.execute(
            pgsql.SQL("drop database if exists {} with (force)").format(pgsql.Identifier(name))
        )
        admin.close()


@pytest.fixture
def reader_db(reader_url: str) -> ReaderDatabase:
    return ReaderDatabase(SecretStr(reader_url))


@pytest.fixture
def agent_db_url() -> Iterator[str]:
    """A fresh, empty database for the agent's own data (checkpoints, usage)."""
    admin_url = os.environ.get(ADMIN_URL_ENV, DEFAULT_ADMIN_URL)
    try:
        admin = psycopg.connect(admin_url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        _unavailable(f"no Postgres at {ADMIN_URL_ENV} (default: Reelplane's docker-compose one)")
    name = f"pagerbrain_agent_test_{secrets.token_hex(4)}"
    try:
        admin.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
        yield urlunsplit(urlsplit(admin_url)._replace(path=f"/{name}"))
    finally:
        admin.execute(
            pgsql.SQL("drop database if exists {} with (force)").format(pgsql.Identifier(name))
        )
        admin.close()
