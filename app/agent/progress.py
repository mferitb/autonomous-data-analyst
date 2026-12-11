"""
Live progress of an analysis: turns the agent's tool calls into small,
user-facing step events (shown in the UI while the model works).
"""

import logging
from typing import Any, Callable, Dict

from langchain_core.agents import AgentAction
from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)

# What the user sees for each tool. The detail (the SQL, the table names) is
# shown below the label.
_LABELS = {
    "sql_db_list_tables": "Looking up the tables",
    "sql_db_schema": "Reading the table structure",
    "sql_db_query_checker": "Double-checking the SQL",
    "sql_db_query": "Running SQL",
    "get_current_system_date": "Checking today's date",
    "_Exception": "Fixing the answer format",
}
_DETAIL_TOOLS = {"sql_db_schema", "sql_db_query_checker", "sql_db_query"}
_MAX_DETAIL = 2000


def _tool_input_text(tool_input: Any) -> str:
    if isinstance(tool_input, dict):
        tool_input = next(iter(tool_input.values()), "")
    return str(tool_input).strip()[:_MAX_DETAIL]


class StepReporter(BaseCallbackHandler):
    """
    Calls `emit` with:
      {"type": "step", "tool": ..., "label": ..., "detail": ...}  when the agent picks a tool
      {"type": "step_error", "tool": ..., "detail": ...}           when that tool returned an error
    """

    raise_error = False   # a broken listener must never break the analysis

    def __init__(self, emit: Callable[[Dict[str, Any]], None]):
        self.emit = emit
        self._tool = ""

    def on_agent_action(self, action: AgentAction, **kwargs: Any) -> None:
        self._tool = action.tool
        event = {"type": "step", "tool": action.tool, "label": _LABELS.get(action.tool, f"Using {action.tool}")}
        if action.tool in _DETAIL_TOOLS:
            event["detail"] = _tool_input_text(action.tool_input)
        self.emit(event)

    def on_tool_end(self, output: Any, **kwargs: Any) -> None:
        text = str(getattr(output, "content", output))
        if text.startswith("Error:"):
            self.emit({"type": "step_error", "tool": self._tool, "detail": text[:300]})
