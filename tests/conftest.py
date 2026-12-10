"""
Shared fixtures.

Unit tests need no services: the agent is replaced by fakes. Integration tests
(marked `integration`) need the test PostgreSQL database; they are skipped when
it is not reachable, or fail if REQUIRE_DB=1 (as in CI).
"""

import os
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.agents import AgentAction

import app.agent.core as core
from app.config import settings
from app.main import app
from app.security import rate_limiter


@pytest.fixture(autouse=True)
def reset_agent():
    """Never let one test's agent leak into the next one."""
    core._analyst = None
    yield
    core._analyst = None


@pytest.fixture(autouse=True)
def default_access_control(monkeypatch):
    """Known access-control settings (a local .env must not change test results)
    and fresh rate-limit counters for every test."""
    monkeypatch.setattr(settings, "API_KEYS", "")
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 10)
    monkeypatch.setattr(settings, "MAX_CONCURRENT_ANALYSES", 2)
    rate_limiter.reset()
    yield
    rate_limiter.reset()


@pytest.fixture
def client():
    # No `with`: the lifespan warm-up (which would try to reach Postgres) is not run.
    return TestClient(app)


# ── Fakes for unit tests ─────────────────────────────────────────────────────

def query_step(sql: str, observation: str = "[(1,)]"):
    """One intermediate step in which the agent ran `sql` with the SQL tool."""
    return (AgentAction(tool="sql_db_query", tool_input=sql, log=""), observation)


@dataclass
class FakeExecutor:
    output: str = ""
    steps: list = field(default_factory=list)
    error: Exception | None = None

    def invoke(self, _inputs: dict, config: dict | None = None) -> dict:
        # Replay the steps to callback handlers, as the real AgentExecutor does
        for handler in (config or {}).get("callbacks", []):
            for action, observation in self.steps:
                handler.on_agent_action(action)
                handler.on_tool_end(observation)
        if self.error is not None:
            raise self.error
        return {"output": self.output, "intermediate_steps": self.steps}


@dataclass
class FakeDB:
    """Stands in for ReadOnlySQLDatabase: records what was re-executed."""
    result: dict = field(default_factory=lambda: {
        "columns": ["n"], "data": [{"n": 5}], "row_count": 1, "truncated": False,
    })
    error: Exception | None = None
    executed: list = field(default_factory=list)

    def fetch_result(self, sql: str, max_rows: int) -> dict:
        self.executed.append((sql, max_rows))
        if self.error is not None:
            raise self.error
        return self.result

    def run(self, _sql: str) -> Any:
        if self.error is not None:
            raise self.error
        return "[(1,)]"


@pytest.fixture
def fake_agent():
    """Install a fake agent: fake_agent(executor=..., db=...) -> (executor, db)."""
    def install(executor: FakeExecutor | None = None, db: FakeDB | None = None):
        executor = executor or FakeExecutor()
        db = db or FakeDB()
        core._analyst = core.Analyst(db=db, executor=executor)
        return executor, db
    return install


# ── Real database for integration tests ──────────────────────────────────────

@pytest.fixture(scope="session")
def pg_db():
    """ReadOnlySQLDatabase connected to the test Postgres as the read-only role."""
    try:
        db = core.build_database()
        db.run("SELECT 1")
    except Exception as e:  # noqa: BLE001 - any failure means "no test database"
        message = f"test PostgreSQL not reachable ({type(e).__name__}); see README > Running the tests"
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return db
