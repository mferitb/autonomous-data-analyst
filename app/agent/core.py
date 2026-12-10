import json
import re
from typing import Any, Dict

from langchain_community.agent_toolkits import SQLDatabaseToolkit
from langchain_community.agent_toolkits import create_sql_agent
from langchain_ollama import ChatOllama
from app.config import settings
from app.agent.sql_guard import ReadOnlySQLDatabase
from app.agent.tools import get_current_system_date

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

When you have the final result, write your Final Answer as a JSON code block with
these four keys: "answer" (plain English summary), "sql_used" (the SQL you ran),
"row_count" (integer), and "data" (array of result row objects, max 20 rows).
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
    agent_executor_kwargs={"handle_parsing_errors": _handle_parse_error},
    prefix=SYSTEM_PREFIX,
    max_iterations=20,
    max_execution_time=120,
)


# ── Public API ────────────────────────────────────────────────────────────────

def ask_data_analyst(user_query: str) -> Dict[str, Any]:
    """
    Passes the natural language query from the user to the SQL agent.
    Returns a structured dict: answer, sql_used, row_count, data.
    """
    try:
        response = agent_executor.invoke({"input": user_query})
        raw_output = response.get("output", "")

        # Detect iteration / time limit
        if not raw_output or any(
            kw in raw_output.lower()
            for kw in ("iteration limit", "time limit")
        ):
            return {
                "answer": (
                    "The agent could not complete the query within the allowed steps. "
                    "Try rephrasing your question more specifically."
                ),
                "sql_used": None,
                "row_count": 0,
                "data": [],
            }

        # Detect when handle_parsing_errors fed back an error string as the output
        if "output parsing error" in raw_output.lower() or "could not parse" in raw_output.lower():
            # Try to rescue JSON embedded inside the error message
            parsed = _extract_json(raw_output)
            if parsed:
                parsed.setdefault("sql_used", None)
                parsed.setdefault("row_count", len(parsed.get("data", [])))
                parsed.setdefault("data", [])
                return parsed
            return {
                "answer": (
                    "The agent produced a result but could not format it correctly. "
                    "Try rephrasing your question."
                ),
                "sql_used": None,
                "row_count": 0,
                "data": [],
            }

        # Normal path: try to parse JSON from the output
        parsed = _extract_json(raw_output)
        if parsed:
            parsed.setdefault("sql_used", None)
            parsed.setdefault("row_count", len(parsed.get("data", [])))
            parsed.setdefault("data", [])
            return parsed

        # Fallback: plain-text answer (model didn't return JSON)
        return {
            "answer": raw_output.strip(),
            "sql_used": None,
            "row_count": 0,
            "data": [],
        }

    except Exception as e:
        return {
            "answer": f"Agent error: {str(e)}",
            "sql_used": None,
            "row_count": 0,
            "data": [],
        }