"""SELECT-only checking for the SQL tool: the second layer, in front of the database role.

The first layer is the database itself: `oncall_reader` can read only the `oncall` views,
in read-only transactions with a 5 s timeout (Reelplane migration 0012). This module refuses
anything else before it is sent, so a bad query costs nothing and the model gets a clear
reason it can act on:

- exactly one statement, a SELECT (CTEs and UNION/INTERSECT/EXCEPT included);
- no writes anywhere in the tree (a data-modifying CTE is still a write), no SELECT INTO,
  no row locks;
- relations only from the `oncall` schema, a few harmless catalog views, and its own CTEs;
- no functions that sleep, read files, open connections, change settings, run SQL given as
  a string, or signal other sessions.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from pagerbrain.tools.base import ToolError

MAX_QUERY_CHARS = 4000

ONCALL_SCHEMA = "oncall"
# Read-only catalog views worth having (e.g. "was an index dropped?").
ALLOWED_CATALOG = frozenset({"pg_indexes", "pg_stat_user_tables", "pg_stat_user_indexes"})

# Asked for often, refused always: they show other sessions' query text. The safe view instead.
_SESSION_CATALOG = frozenset({"pg_stat_activity", "pg_locks"})
_SESSION_HINT = (
    ". For sessions and locks read oncall.connections: one row per application_name and state, "
    "with connections, waiting_on_lock, oldest_transaction_age_s and max_connections"
)

_WRITE_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Copy,
    exp.Set,
    exp.Into,
    exp.Lock,
    exp.TruncateTable,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Grant,
)

_BANNED_PREFIXES = (
    "pg_sleep",
    "pg_read",
    "pg_ls_",
    "pg_stat_file",
    "pg_file",
    "lo_",
    "dblink",
    "pg_terminate",
    "pg_cancel",
    "pg_reload",
    "pg_rotate",
    "pg_advisory",
    "pg_try_advisory",
    "pg_notify",
    "pg_promote",
    "pg_switch",
    "pg_create",
    "pg_drop",
    "pg_logical",
    "pg_replication",
    "query_to_",
    "table_to_",
    "cursor_to_",
    "schema_to_",
    "database_to_",
)
_BANNED_NAMES = frozenset({"set_config", "nextval", "setval", "txid_current", "pg_current_xact_id"})


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _check_function(node: exp.Func) -> None:
    name = _function_name(node)
    if name in _BANNED_NAMES or name.startswith(_BANNED_PREFIXES):
        raise ToolError(f"refused: function {name}() is not allowed")


def _check_relation(table: exp.Table, cte_names: set[str]) -> None:
    name = str(table.name).lower()
    schema = str(table.db).lower()
    if not name:
        return  # a function in FROM (e.g. generate_series): checked as a function
    if table.catalog:
        raise ToolError(f"refused: cross-database reference {table.sql(dialect='postgres')}")
    if schema == ONCALL_SCHEMA:
        return
    if schema in ("", "pg_catalog") and name in ALLOWED_CATALOG:
        return
    # Unqualified names resolve to pg_catalog first, then oncall (the role's search_path), and
    # every catalog relation starts with pg_: so anything else is an oncall view or a CTE.
    if schema == "" and (name in cte_names or not name.startswith("pg_")):
        return
    raise ToolError(
        f"refused: {table.sql(dialect='postgres')} is outside the oncall schema "
        f"(readable: oncall.* views, {', '.join(sorted(ALLOWED_CATALOG))})"
        + (_SESSION_HINT if name in _SESSION_CATALOG else "")
    )


def referenced_views(query: str) -> set[str]:
    """The oncall views a query reads (qualified or not), for error hints. Never raises."""
    try:
        tree = sqlglot.parse_one(query, read="postgres")
    except ParseError:
        return set()
    ctes = {str(cte.alias).lower() for cte in tree.find_all(exp.CTE)}
    return {
        str(t.name).lower()
        for t in tree.find_all(exp.Table)
        if t.name
        and str(t.db).lower() in ("", ONCALL_SCHEMA)
        and str(t.name).lower() not in ctes
        and not str(t.name).lower().startswith("pg_")
    }


def check_select(query: str) -> str:
    """Returns the query if it is a single safe SELECT; raises ToolError otherwise."""
    if len(query) > MAX_QUERY_CHARS:
        raise ToolError(f"refused: query longer than {MAX_QUERY_CHARS} characters")
    try:
        statements = [s for s in sqlglot.parse(query, read="postgres") if s is not None]
    except ParseError as error:
        raise ToolError(f"refused: could not parse the query ({str(error)[:200]})") from None
    if len(statements) != 1:
        raise ToolError("refused: send exactly one statement")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise ToolError(f"refused: only SELECT is allowed (got {tree.key.upper()})")
    for node in tree.walk():
        if isinstance(node, _WRITE_NODES):
            raise ToolError(f"refused: {node.key.upper()} is not allowed in a read-only query")
    cte_names = {str(cte.alias).lower() for cte in tree.find_all(exp.CTE)}
    for function in tree.find_all(exp.Func):
        _check_function(function)
    for table in tree.find_all(exp.Table):
        _check_relation(table, cte_names)
    return query
