import json
import logging
import re
from typing import Any, Dict

from langchain_community.agent_toolkits import SQLDatabaseToolkit
from langchain_community.agent_toolkits import create_sql_agent
from langchain_ollama import ChatOllama
from app.config import settings
from app.agent.results import last_successful_query
from app.agent.sql_guard import ReadOnlySQLDatabase
from app.agent.tools import get_current_system_date

logger = logging.getLogger(__name__)

# 1. Database — read-only role, read-only session, statement timeout,
#    and every query validated by sql_guard before it is executed.
db = ReadOnlySQLDatabase.from_uri(
    settings.analyst_database_url,
    sample_rows_in_table_info=3,
    engine_args={
        "connect_args": {
            "options": (
                "-c default_transaction_read_only=on "
                f"-c statement_timeout={settings.SQL_STATEMENT_TIMEOUT_MS}"
            )
        },
        "pool_pre_ping": True,
    },
)

# 2. LLM (local Ollama)
llm = ChatOllama(
    model="llama3.1",
    temperature=0,
    base_url="http://host.docker.internal:11434"
)

# 3. Toolkit
toolkit = SQLDatabaseToolkit(db=db, llm=llm)

# 4. Custom tools
custom_tools = [get_current_system_date]

# 5. System prompt — kept minimal to not interfere with the ReAct agent's
#    own Thought → Action → Observation → Final Answer loop.
#    Do NOT add numbered workflow steps — they cause Llama to output plain text
#    instead of proper ReAct tool-call format.
SYSTEM_PREFIX = """You are an expert SQL data analyst assistant operating inside a business
intelligence system. You have READ-ONLY access to the analytics database: only single
SELECT queries are allowed. Never attempt INSERT, UPDATE, DELETE, DDL or any other
statement that changes data or settings; if the user asks for that, explain that you
can only read data.

Your only job is to answer the user's question using the available SQL tools.
Always use the tools — never refuse or make up an answer without querying the database.

When you have the result, write your Final Answer as a short plain-English summary
that answers the question. Do not list every row and do not repeat the SQL: the
application shows the executed query and its rows to the user itself.
"""


# ── Helpers ──────────────────────────────────────────────────────────────────

def _extract_json(text: str) -> Dict[str, Any] | None:
    """Try to extract a JSON object from any text (model output or error messages)."""
    # 1. Fenced ```json ... ``` block
    match = re.search(r"```(?:json)?\s*([\s\S]+?)```", text, re.IGNORECASE)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except json.JSONDecodeError:
            pass
    # 2. Bare JSON object anywhere in the text
    match = re.search(r"\{[\s\S]+?\}", text)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    # 3. Greedy bare JSON (multiline objects with nested structures)
    match = re.search(r"\{[\s\S]+\}", text)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return None


def _handle_parse_error(error: Exception) -> str:
    """
    Custom handler for ReAct output parsing failures.

    Llama 3.1 sometimes writes "Here is the final answer: ..." instead of the
    exact "Final Answer: ..." keyword the ReAct parser requires. When that happens
    LangChain raises an OutputParserException whose message contains the raw LLM
    output. We extract any valid JSON from that raw output and return it as a
    properly-formatted Final Answer so the agent stops instead of retrying.
    """
    raw = getattr(error, "llm_output", "") or str(error)

    # Try to salvage a JSON result from the raw model output
    parsed = _extract_json(raw)
    if parsed:
        return f"Final Answer: {json.dumps(parsed)}"

    # No JSON found — ask the model to retry with the correct keyword
    return (
        "Parsing error: your previous response did not start with 'Final Answer:'. "
        "Please provide your answer now starting with exactly: Final Answer: <your answer>"
    )


# 6. Agent executor
agent_executor = create_sql_agent(
    llm=llm,
    toolkit=toolkit,
    extra_tools=custom_tools,
    verbose=True,
    agent_executor_kwargs={
        "handle_parsing_errors": _handle_parse_error,
        # Needed to recover the SQL the agent actually executed
        "return_intermediate_steps": True,
    },
    prefix=SYSTEM_PREFIX,
    max_iterations=20,
    max_execution_time=120,
)


# ── Public API ────────────────────────────────────────────────────────────────

_LIMIT_MESSAGE = (
    "The agent could not complete the query within the allowed steps. "
    "Try rephrasing your question more specifically."
)
_FORMAT_MESSAGE = (
    "The agent produced a result but could not format its answer correctly. "
    "Try rephrasing your question."
)


def _empty_result(answer: str) -> Dict[str, Any]:
    return {
        "answer": answer,
        "sql_used": None,
        "columns": [],
        "row_count": 0,
        "data": [],
        "truncated": False,
    }


def _answer_text(raw_output: str) -> str:
    """Turn the agent's final output into the plain-English answer shown to the user."""
    lowered = raw_output.lower()
    if not raw_output.strip() or "iteration limit" in lowered or "time limit" in lowered:
        return _LIMIT_MESSAGE

    # Older-style or stray JSON answers: keep only the summary text
    parsed = _extract_json(raw_output)
    if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
        return parsed["answer"].strip()

    if "output parsing error" in lowered or "could not parse" in lowered:
        return _FORMAT_MESSAGE

    return raw_output.strip()


def ask_data_analyst(user_query: str) -> Dict[str, Any]:
    """
    Passes the natural language query from the user to the SQL agent.

    Returns a dict with: answer, sql_used, columns, row_count, data, truncated.
    Only `answer` is written by the LLM. The other fields come from re-running
    the last SQL query the agent successfully executed, so the rows shown to the
    user are always real database rows.
    """
    try:
        response = agent_executor.invoke({"input": user_query})
    except Exception:
        logger.exception("Agent failed for query: %r", user_query)
        return _empty_result("The agent ran into an internal error. Please try again.")

    result = _empty_result(_answer_text(response.get("output") or ""))

    sql = last_successful_query(response.get("intermediate_steps"))
    if sql is None:
        return result

    try:
        result.update(db.fetch_result(sql, settings.MAX_RESULT_ROWS))
        result["sql_used"] = sql
    except Exception:
        # The agent's query worked moments ago; if re-running it fails we still
        # return the answer, but no rows we cannot vouch for.
        logger.exception("Re-running the agent's SQL failed: %s", sql)

    return result
