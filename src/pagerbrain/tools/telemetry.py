"""Can silence be trusted? Whether logs and metrics are still arriving.

Reelplane keeps its logs and metrics in the same Postgres it runs on. If that database is in
trouble, or the writers have stopped, "no errors found" may mean nobody could record any. This
module says so next to every log and metric result, from two facts: how old the newest entry
of each service is, and how much pressure the database is under.
"""

from __future__ import annotations

from pagerbrain.tools.base import ToolError
from pagerbrain.tools.db import ReaderDatabase

# Above this share of max_connections, a service may fail to get a connection to log with.
CONNECTION_PRESSURE = 0.8
SILENT_AFTER_S = 120

_NEWEST_QUERY = """
select service, extract(epoch from now() - max(ts))::integer as age_s,
       count(*) filter (where ts > now() - interval '5 minutes') as last_5m,
       count(*) filter (where ts <= now() - interval '5 minutes') as previous_5m
  from oncall.logs
 where ts > now() - interval '10 minutes'
 group by service
 order by service
"""
_PRESSURE_QUERY = """
select coalesce(sum(connections), 0)::integer, coalesce(max(max_connections), 0)::integer,
       coalesce(sum(waiting_on_lock), 0)::integer
  from oncall.connections
"""


def database_pressure(db: ReaderDatabase) -> list[str]:
    """What is wrong with the database right now, as short phrases (empty: nothing seen)."""
    rows = db.query(_PRESSURE_QUERY, max_rows=1).rows
    if not rows:
        return []
    used, limit, waiting = rows[0]
    problems = []
    if limit and used >= CONNECTION_PRESSURE * limit:
        problems.append(f"{used} of {limit} connections in use")
    if waiting:
        problems.append(f"{waiting} session(s) waiting on a lock")
    return problems


def telemetry_line(db: ReaderDatabase) -> str:
    """Is telemetry flowing, and may an empty result be read as "healthy"?"""
    try:
        newest = db.query(_NEWEST_QUERY, max_rows=10).rows
        problems = database_pressure(db)
    except ToolError as error:
        return f"Telemetry: BLIND, its database can't be read ({error}). Silence proves nothing."
    if not newest:
        text = "Telemetry: no service has logged anything in the last 10 min."
        problems = ["nothing is arriving", *problems]
    else:
        ages = ", ".join(
            f"{service} {age} s ago ({last} in the last 5 min, {before} in the 5 before)"
            for service, age, last, before in newest
        )
        text = f"Telemetry: newest log entries: {ages}."
        if min(age for _, age, _, _ in newest) > SILENT_AFTER_S:
            problems = [f"no entry from any service for over {SILENT_AFTER_S} s", *problems]
    if not problems:
        return f"{text} Entries are arriving."
    return (
        f"{text} UNRELIABLE: {'; '.join(problems)}. Logs and metrics are written to this same "
        "database, so missing errors or zero counts may mean they could not be recorded."
    )
