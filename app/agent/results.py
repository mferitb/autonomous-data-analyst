"""
Helpers that turn the agent's work into trustworthy structured results.

The LLM only writes the plain-English answer. Every structured field the API
returns (sql_used, columns, data, row_count) comes from executing the SQL the
agent actually ran, never from text the model typed.
"""

import datetime as dt
import decimal
import math
import uuid
from typing import Any, Iterable, List, Optional, Sequence, Tuple

# Name of LangChain's SQL execution tool (QuerySQLDatabaseTool)
QUERY_TOOL_NAME = "sql_db_query"


def last_successful_query(intermediate_steps: Optional[Iterable[Tuple[Any, Any]]]) -> Optional[str]:
    """
    Return the SQL of the last `sql_db_query` call that did not fail.

    `intermediate_steps` is AgentExecutor's list of (AgentAction, observation).
    The last successful query is the one whose result the agent's final answer
    is based on.
    """
    for action, observation in reversed(list(intermediate_steps or [])):
        if getattr(action, "tool", None) != QUERY_TOOL_NAME:
            continue
        if isinstance(observation, str) and observation.startswith("Error:"):
            continue
        tool_input = getattr(action, "tool_input", None)
        if isinstance(tool_input, dict):
            tool_input = tool_input.get("query")
        if isinstance(tool_input, str) and tool_input.strip():
            return tool_input.strip()
    return None


def unique_columns(names: Sequence[str]) -> List[str]:
    """Make column names unique (`count`, `count` -> `count`, `count_2`) so no value is lost."""
    seen: dict = {}
    result = []
    for name in names:
        name = str(name) if name else "column"
        if name in seen:
            seen[name] += 1
            candidate = f"{name}_{seen[name]}"
            while candidate in seen:
                seen[name] += 1
                candidate = f"{name}_{seen[name]}"
            name = candidate
        seen.setdefault(name, 1)
        result.append(name)
    return result


def to_jsonable(value: Any) -> Any:
    """Convert a database value to something JSON can represent without loss of meaning."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return str(value)
        if value == value.to_integral_value() and value.as_tuple().exponent >= 0:
            return int(value)
        return float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary {len(bytes(value))} bytes>"
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    return str(value)
