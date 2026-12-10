"""
Application-level SQL guard.

The database role the agent connects with is already read-only; this module is
a second, independent layer that rejects anything other than a single read-only
query before it ever reaches PostgreSQL.
"""

from typing import Any, Dict

import sqlglot
from langchain_community.utilities import SQLDatabase
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.agent.results import to_jsonable, unique_columns


class UnsafeQueryError(SQLAlchemyError):
    """
    Raised when a statement is not a single read-only query.

    Subclasses SQLAlchemyError so LangChain's query tool returns the message to
    the agent as "Error: ..." (letting it retry with a SELECT) instead of
    crashing the whole request.
    """


# Statement / clause types that write, change schema, change session state,
# take locks or touch the file system. Any of these anywhere in the tree
# (including inside a CTE or subquery) is rejected.
_FORBIDDEN_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,   # anything sqlglot only passes through (VACUUM, DO, CALL, ...)
    exp.Set,
    exp.Copy,
    exp.Grant,
    exp.Revoke,
    exp.Lock,      # SELECT ... FOR UPDATE / FOR SHARE
    exp.Into,      # SELECT ... INTO new_table
)

# Functions that are valid inside a SELECT but have side effects.
_FORBIDDEN_FUNCTIONS = {
    "pg_sleep",
    "pg_sleep_for",
    "pg_sleep_until",
    "set_config",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "lo_import",
    "lo_export",
    "dblink",
    "dblink_exec",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_advisory_lock",
    "pg_advisory_xact_lock",
    "nextval",
    "setval",
}


def _function_name(func: exp.Func) -> str:
    if isinstance(func, exp.Anonymous):
        return func.name.lower()
    return func.sql_name().lower()


def validate_read_only(sql: str) -> None:
    """Raise UnsafeQueryError unless `sql` is exactly one read-only query."""
    if not sql or not sql.strip():
        raise UnsafeQueryError("Empty SQL statement.")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except SqlglotError as e:
        raise UnsafeQueryError(f"Could not parse SQL: {e}") from e

    if len(statements) != 1:
        raise UnsafeQueryError(
            f"Only a single SQL statement is allowed (got {len(statements)})."
        )

    statement = statements[0]
    if not isinstance(statement, exp.Query):
        raise UnsafeQueryError(
            f"Only read-only SELECT queries are allowed (got {statement.key.upper()})."
        )

    forbidden = statement.find(*_FORBIDDEN_NODES)
    if forbidden is not None:
        raise UnsafeQueryError(
            f"Only read-only SELECT queries are allowed ({forbidden.key.upper()} is not permitted)."
        )

    for func in statement.find_all(exp.Func):
        name = _function_name(func)
        if name in _FORBIDDEN_FUNCTIONS:
            raise UnsafeQueryError(f"Function {name}() is not permitted.")


class ReadOnlySQLDatabase(SQLDatabase):
    """SQLDatabase that validates every raw SQL string before executing it."""

    def _execute(self, command: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(command, str):
            validate_read_only(command)
        return super()._execute(command, *args, **kwargs)

    def fetch_result(self, sql: str, max_rows: int) -> Dict[str, Any]:
        """
        Execute `sql` and return its real result as structured data.

        Returns `columns`, up to `max_rows` rows in `data`, the total `row_count`
        and whether `data` was `truncated`. Rows are streamed with a server-side
        cursor, so counting a large result does not load it into memory.
        """
        validate_read_only(sql)
        with self._engine.connect() as connection:
            result = connection.execution_options(stream_results=True).execute(text(sql))
            columns = unique_columns(list(result.keys()))
            data = [
                {col: to_jsonable(value) for col, value in zip(columns, row, strict=True)}
                for row in result.fetchmany(max_rows)
            ]
            row_count = len(data)
            for chunk in result.partitions(1000):
                row_count += len(chunk)
        return {
            "columns": columns,
            "data": data,
            "row_count": row_count,
            "truncated": row_count > len(data),
        }
