"""
Application-level SQL guard.

The database role the agent connects with is already read-only; this module is
a second, independent layer that rejects anything other than a single read-only
query before it ever reaches PostgreSQL.
"""

from typing import Any, Dict, List, Optional, Sequence

import sqlglot
from sqlalchemy import MetaData, Table, create_engine, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateTable
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.agent.results import to_jsonable, unique_columns


class UnsafeQueryError(SQLAlchemyError):
    """
    Raised when a statement is not a single read-only query.

    Subclasses SQLAlchemyError so the query tool returns the message to the
    agent as "Error: ..." (letting it retry with a SELECT), exactly like a
    database error, instead of crashing the whole request.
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


class ReadOnlySQLDatabase:
    """
    The agent's view of the database: table names, schemas with sample rows,
    and query execution. Every raw SQL string is validated before it runs.
    """

    def __init__(
        self,
        engine: Engine,
        sample_rows_in_table_info: int = 3,
        max_string_length: int = 300,
        max_observation_rows: int = 50,
    ):
        self._engine = engine
        self.sample_rows_in_table_info = sample_rows_in_table_info
        self.max_string_length = max_string_length
        self.max_observation_rows = max_observation_rows
        self._metadata = MetaData()

    @classmethod
    def from_uri(cls, uri: str, engine_args: Optional[Dict[str, Any]] = None, **kwargs: Any) -> "ReadOnlySQLDatabase":
        return cls(create_engine(uri, **(engine_args or {})), **kwargs)

    @property
    def engine(self) -> Engine:
        return self._engine

    @property
    def dialect(self) -> str:
        return self._engine.dialect.name

    # ── Schema ───────────────────────────────────────────────────────────────

    def get_usable_table_names(self) -> List[str]:
        inspector = inspect(self._engine)
        return sorted(set(inspector.get_table_names()) | set(inspector.get_view_names()))

    def get_table_info(self, table_names: Optional[Sequence[str]] = None) -> str:
        """CREATE TABLE statement, table comment and sample rows for each table."""
        usable = self.get_usable_table_names()
        names = list(usable if table_names is None else table_names)
        missing = sorted(set(names) - set(usable))
        if missing:
            raise ValueError(f"table_names {set(missing)} not found in database")

        infos = []
        for name in sorted(set(names)):
            table = self._reflect(name)
            info = str(CreateTable(table).compile(self._engine)).rstrip()
            if table.comment:
                info += f"\n\n/* {table.comment} */"
            if self.sample_rows_in_table_info:
                info += f"\n\n/*\n{self._sample_rows(table)}\n*/"
            infos.append(info)
        return "\n\n".join(infos)

    def _reflect(self, name: str) -> Table:
        if name not in self._metadata.tables:
            Table(name, self._metadata, autoload_with=self._engine)
        return self._metadata.tables[name]

    def _sample_rows(self, table: Table) -> str:
        with self._engine.connect() as connection:
            rows = connection.execute(select(table).limit(self.sample_rows_in_table_info)).fetchall()
        lines = ["\t".join(column.name for column in table.columns)]
        lines += ["\t".join(str(value)[:100] for value in row) for row in rows]
        return f"{self.sample_rows_in_table_info} rows from {table.name} table:\n" + "\n".join(lines)

    # ── Queries ──────────────────────────────────────────────────────────────

    def run(self, sql: str) -> str:
        """
        Validate and execute `sql`; return the rows as text for the agent.

        At most `max_observation_rows` rows are shown, so a large result cannot
        flood the model's context; the full result is fetched separately for the
        user (see fetch_result).
        """
        validate_read_only(sql)
        with self._engine.connect() as connection:
            result = connection.execute(text(sql))
            if not result.returns_rows:
                return ""
            rows = result.fetchmany(self.max_observation_rows + 1)
        shown = [tuple(self._shorten(value) for value in row) for row in rows[: self.max_observation_rows]]
        if not shown:
            return ""
        text_rows = str(shown)
        if len(rows) > self.max_observation_rows:
            text_rows += (
                f"\n(Only the first {self.max_observation_rows} rows are shown. "
                "Aggregate or add a LIMIT if you need fewer rows.)"
            )
        return text_rows

    def _shorten(self, value: Any) -> Any:
        if isinstance(value, str) and len(value) > self.max_string_length:
            return value[: self.max_string_length - 3].rsplit(" ", 1)[0] + "..."
        return value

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
