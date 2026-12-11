"""The read-only connection to Reelplane's database, as `oncall_reader`.

Each query opens a short connection in a read-only transaction with a 5 s statement timeout
(set here too, in case the role's own settings are ever missing), fetches at most a capped
number of rows, and closes. A remote database is only reached over TLS with a verified
certificate: Supabase hosts against Supabase's root CA (bundled, public), others against the
system's CAs, like Reelplane itself does.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
from psycopg import sql as pgsql
from pydantic import SecretStr

from pagerbrain.tools.base import ToolError

CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_MS = 5000
MAX_CELL_CHARS = 300
_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1", "[::1]"})


@dataclass(frozen=True, slots=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool


def _supabase_ca() -> str:
    return str(Path(str(resources.files("pagerbrain") / "certs" / "supabase-ca.pem")))


def connection_kwargs(url: str) -> dict[str, Any]:
    """libpq options for `url`: as given locally, verified TLS for anything remote."""
    host = urlsplit(url).hostname or ""
    kwargs: dict[str, Any] = {
        "connect_timeout": CONNECT_TIMEOUT_S,
        "application_name": "pagerbrain",
        "options": (
            f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on"
        ),
    }
    if host in _LOCAL_HOSTS:
        return kwargs
    kwargs["sslmode"] = "verify-full"
    supabase = host.endswith((".supabase.co", ".supabase.com"))
    kwargs["sslrootcert"] = _supabase_ca() if supabase else "system"
    return kwargs


def cell(value: object) -> str:
    """One value as compact text: JSON for objects, one line, at most 300 characters."""
    if value is None:
        return "null"
    if isinstance(value, datetime):
        text = value.isoformat(timespec="seconds")
    elif isinstance(value, date | Decimal):
        text = str(value)
    elif isinstance(value, dict | list):
        text = json.dumps(value, separators=(",", ":"), default=str)
    else:
        text = str(value)
    text = text.replace("\n", "\\n")
    return text if len(text) <= MAX_CELL_CHARS else f"{text[:MAX_CELL_CHARS]}…"


def format_table(result: QueryResult) -> str:
    """Rows as a compact pipe-separated table, with a row count line."""
    if not result.columns:
        return "(no columns)"
    lines = [" | ".join(result.columns)]
    lines += [" | ".join(cell(v) for v in row) for row in result.rows]
    more = " (more rows exist; narrow the query)" if result.truncated else ""
    lines.append(f"({len(result.rows)} row{'s' if len(result.rows) != 1 else ''}{more})")
    return "\n".join(lines)


class ReaderDatabase:
    """Runs parameterised, read-only queries as `oncall_reader`."""

    def __init__(self, url: SecretStr | None) -> None:
        self._url = url

    def query(
        self,
        sql: str | pgsql.SQL | pgsql.Composed,
        params: Sequence[Any] | None = None,
        max_rows: int = 50,
    ) -> QueryResult:
        if self._url is None or not self._url.get_secret_value().strip():
            raise ToolError("not configured: REELPLANE_READER_DATABASE_URL is not set")
        url = self._url.get_secret_value()
        try:
            with (
                psycopg.connect(url, **connection_kwargs(url)) as conn,
                conn.transaction(),
                conn.cursor() as cur,
            ):
                # Read-only, locked in: once a query has run, the transaction's mode can't be
                # changed back (a `set transaction read write` in `sql` would otherwise work).
                cur.execute("set transaction read only")
                cur.execute("select 1")
                cur.execute(sql, params)
                columns = [d.name for d in cur.description or []]
                rows = cur.fetchmany(max_rows + 1) if cur.description else []
        except psycopg.errors.QueryCanceled:
            raise ToolError(
                f"query cancelled after {STATEMENT_TIMEOUT_MS // 1000} s (statement timeout); "
                "narrow the time range or filter more"
            ) from None
        except psycopg.OperationalError as error:
            raise ToolError(f"database unreachable: {_first_line(error)}") from None
        except psycopg.Error as error:
            raise ToolError(f"database error: {_first_line(error)}") from None
        return QueryResult(columns, list(rows[:max_rows]), truncated=len(rows) > max_rows)


def _first_line(error: Exception) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:300]
