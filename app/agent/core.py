import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

import httpx
import ollama
from langchain_ollama import ChatOllama

from app.agent.progress import StepReporter
from app.agent.results import last_successful_query
from app.agent.sql_guard import ReadOnlySQLDatabase
from app.agent.sql_tools import create_sql_react_agent
from app.agent.tools import get_current_system_date
from app.config import settings

logger = logging.getLogger(__name__)


class AgentUnavailableError(RuntimeError):
    """The database or the LLM the agent depends on cannot be reached right now."""


# Custom tools given to the agent next to the SQL tools
custom_tools = [get_current_system_date]

# System prompt — kept minimal to not interfere with the ReAct agent's
#    own Thought → Action → Observation → Final Answer loop.
#    Do NOT add numbered workflow steps — they cause Llama to output plain text
#    instead of proper ReAct tool-call format.
SYSTEM_PREFIX = """You are an expert SQL data analyst assistant operating inside a business
intelligence system. You have READ-ONLY access to the analytics database: only single
SELECT queries are allowed. Never attempt INSERT, UPDATE, DELETE, DDL or any other
statement that changes data or settings; if the user asks for that, explain that you
can only read data.

The database is PostgreSQL: write PostgreSQL SQL only. For dates use CURRENT_DATE,
date_trunc('month', CURRENT_DATE), EXTRACT(YEAR FROM some_date) and INTERVAL '1 month',
and write date literals with a type, as in DATE '2026-01-31'. MySQL functions such as
MONTH(), YEAR(), CURDATE() or DATE_SUB() do not exist in PostgreSQL.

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


# ── Construction (lazy) ──────────────────────────────────────────────────────
# Nothing connects at import time: the app starts even when Postgres or Ollama
# are not up yet, and the agent is built on first use (and retried until it works).

@dataclass
class Analyst:
    db: ReadOnlySQLDatabase
    executor: Any


_analyst: Optional[Analyst] = None
_analyst_lock = threading.Lock()


def build_database() -> ReadOnlySQLDatabase:
    """Read-only role, read-only session, statement timeout, and every query
    validated by sql_guard before it is executed."""
    return ReadOnlySQLDatabase.from_uri(
        settings.analyst_database_url,
        sample_rows_in_table_info=3,
        engine_args={
            "connect_args": {
                "options": (
                    "-c default_transaction_read_only=on "
                    f"-c statement_timeout={settings.SQL_STATEMENT_TIMEOUT_MS}"
                ),
                "connect_timeout": 5,
            },
            "pool_pre_ping": True,
        },
    )


def build_llm() -> ChatOllama:
    return ChatOllama(
        model=settings.OLLAMA_MODEL,
        temperature=0,
        base_url=settings.OLLAMA_BASE_URL,
        client_kwargs={"timeout": settings.OLLAMA_TIMEOUT_SECONDS},
    )


def build_executor(llm: Any, db: ReadOnlySQLDatabase) -> Any:
    return create_sql_react_agent(
        llm,
        db,
        prefix=SYSTEM_PREFIX,
        extra_tools=custom_tools,
        verbose=settings.AGENT_VERBOSE,
        handle_parsing_errors=_handle_parse_error,
        # Needed to recover the SQL the agent actually executed
        return_intermediate_steps=True,
        max_iterations=settings.AGENT_MAX_ITERATIONS,
        max_execution_time=settings.AGENT_MAX_EXECUTION_TIME,
        early_stopping_method="force",
    )


def get_analyst() -> Analyst:
    """Return the shared agent, building it on first use."""
    global _analyst
    if _analyst is None:
        with _analyst_lock:
            if _analyst is None:
                try:
                    db = build_database()
                except Exception as e:
                    logger.warning("Database is not reachable: %s", e)
                    raise AgentUnavailableError("The database is not reachable right now.") from e
                _analyst = Analyst(db=db, executor=build_executor(build_llm(), db))
                logger.info("Agent ready (model=%s)", settings.OLLAMA_MODEL)
    return _analyst


def _llm_unavailable_reason(error: BaseException) -> Optional[str]:
    """If `error` (or its cause) means Ollama cannot serve requests, say why."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ollama.ResponseError) and getattr(error, "status_code", None) == 404:
            return (
                f"The model '{settings.OLLAMA_MODEL}' is not available in Ollama. "
                f"Run: ollama pull {settings.OLLAMA_MODEL}"
            )
        if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionError)):
            return "The language model service (Ollama) is not reachable right now."
        error = error.__cause__ or error.__context__
    return None


# ── Health checks ────────────────────────────────────────────────────────────
# Each returns None when healthy, or a short, safe-to-show problem description.

def check_database() -> Optional[str]:
    try:
        get_analyst().db.run("SELECT 1")
        return None
    except Exception as e:
        logger.warning("Database health check failed: %s", e)
        return "unreachable"


def _model_matches(installed: str, wanted: str) -> bool:
    if installed == wanted:
        return True
    # "llama3.1" matches "llama3.1:latest" (Ollama's default tag)
    return ":" not in wanted and installed == f"{wanted}:latest"


def check_llm() -> Optional[str]:
    try:
        response = httpx.get(f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/tags", timeout=3.0)
        response.raise_for_status()
        models = response.json().get("models", [])
    except Exception as e:
        logger.warning("Ollama health check failed: %s", e)
        return "unreachable"
    names = [m.get("name") or m.get("model") or "" for m in models]
    if not any(_model_matches(name, settings.OLLAMA_MODEL) for name in names):
        return f"model '{settings.OLLAMA_MODEL}' is not pulled (run: ollama pull {settings.OLLAMA_MODEL})"
    return None


# ── Public API ────────────────────────────────────────────────────────────────

_LIMIT_MESSAGE = (
    "The agent could not complete the query within the allowed steps. "
    "Try rephrasing your question more specifically."
)


def _time_limit_message() -> str:
    return (
        f"The agent ran out of time ({settings.AGENT_MAX_EXECUTION_TIME:g} s) before it "
        "could finish. Local models can be slow, especially on the first question while "
        "the model loads: try again, or raise AGENT_MAX_EXECUTION_TIME."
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


def ask_data_analyst(
    user_query: str, on_step: Optional[Callable[[Dict[str, Any]], None]] = None
) -> Dict[str, Any]:
    """
    Passes the natural language query from the user to the SQL agent.

    Returns a dict with: answer, sql_used, columns, row_count, data, truncated.
    Only `answer` is written by the LLM. The other fields come from re-running
    the last SQL query the agent successfully executed, so the rows shown to the
    user are always real database rows.

    `on_step`, if given, is called with a small dict for every tool the agent
    uses (see progress.StepReporter), so callers can show live progress.

    Raises AgentUnavailableError when the database or Ollama cannot be reached.
    """
    analyst = get_analyst()

    started = time.monotonic()
    try:
        if on_step is None:
            response = analyst.executor.invoke({"input": user_query})
        else:
            response = analyst.executor.invoke(
                {"input": user_query}, config={"callbacks": [StepReporter(on_step)]}
            )
    except Exception as e:
        reason = _llm_unavailable_reason(e)
        if reason:
            logger.warning("LLM unavailable: %s", e)
            raise AgentUnavailableError(reason) from e
        logger.exception("Agent failed for query: %r", user_query)
        return _empty_result("The agent ran into an internal error. Please try again.")

    answer = _answer_text(response.get("output") or "")
    # LangChain reports both limits with one message; the clock tells them apart
    if answer == _LIMIT_MESSAGE and time.monotonic() - started >= settings.AGENT_MAX_EXECUTION_TIME:
        answer = _time_limit_message()
    result = _empty_result(answer)

    sql = last_successful_query(response.get("intermediate_steps"))
    if sql is None:
        return result

    try:
        result.update(analyst.db.fetch_result(sql, settings.MAX_RESULT_ROWS))
        result["sql_used"] = sql
    except Exception:
        # The agent's query worked moments ago; if re-running it fails we still
        # return the answer, but no rows we cannot vouch for.
        logger.exception("Re-running the agent's SQL failed: %s", sql)

    return result
