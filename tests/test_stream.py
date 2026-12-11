import json
import threading

from langchain_core.agents import AgentAction

import app.agent.core as core
import app.main as main
from app.agent.core import AgentUnavailableError
from app.agent.progress import StepReporter
from app.config import settings
from app.security import analysis_slots
from tests.conftest import FakeDB, FakeExecutor, query_step


def parse_sse(body: str) -> list[dict]:
    """Events of a text/event-stream body, checking that `event:` matches `type`."""
    events = []
    for frame in body.split("\n\n"):
        lines = [line for line in frame.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        fields = dict(line.split(": ", 1) for line in lines)
        event = json.loads(fields["data"])
        assert fields["event"] == event["type"]
        events.append(event)
    return events


def stream(client, query="How many sales?", headers=None):
    response = client.post("/analyze/stream", json={"query": query}, headers=headers or {})
    return response, (parse_sse(response.text) if response.status_code == 200 else None)


def schema_step(tables="sales, products"):
    return (AgentAction(tool="sql_db_schema", tool_input=tables, log=""), "CREATE TABLE sales (...)")


# ── /analyze/stream ──────────────────────────────────────────────────────────

def test_stream_reports_steps_then_the_result(client, fake_agent):
    fake_agent(executor=FakeExecutor(
        output="There are 5 sales.",
        steps=[
            (AgentAction(tool="sql_db_list_tables", tool_input="", log=""), "products, sales"),
            schema_step(),
            query_step("SELECT count(*) AS n FROM sales", "[(5,)]"),
        ],
    ))

    response, events = stream(client)

    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert [e["type"] for e in events] == ["step", "step", "step", "result"]
    assert events[0] == {"type": "step", "tool": "sql_db_list_tables", "label": "Looking up the tables"}
    assert events[1]["detail"] == "sales, products"
    assert events[2] == {
        "type": "step", "tool": "sql_db_query", "label": "Running SQL", "detail": "SELECT count(*) AS n FROM sales",
    }
    result = events[-1]["result"]
    assert result["answer"] == "There are 5 sales."
    assert result["sql_used"] == "SELECT count(*) AS n FROM sales"
    assert result["data"] == [{"n": 5}]


def test_stream_result_matches_the_plain_endpoint(client, fake_agent):
    fake_agent(executor=FakeExecutor(output="5 sales.", steps=[query_step("SELECT 1")]))

    plain = client.post("/analyze", json={"query": "q"}).json()
    _, events = stream(client, "q")

    assert events[-1]["result"] == plain


def test_stream_reports_tool_errors(client, fake_agent):
    fake_agent(executor=FakeExecutor(output="Done.", steps=[
        query_step("DROP TABLE sales", "Error: Only read-only SELECT queries are allowed (got DROP)."),
        query_step("SELECT 1"),
    ]))

    _, events = stream(client)

    assert [e["type"] for e in events] == ["step", "step_error", "step", "result"]
    assert events[1] == {
        "type": "step_error", "tool": "sql_db_query",
        "detail": "Error: Only read-only SELECT queries are allowed (got DROP).",
    }
    assert events[-1]["result"]["sql_used"] == "SELECT 1"


def test_stream_ends_with_503_event_when_services_are_down(client, monkeypatch):
    def unavailable():
        raise AgentUnavailableError("The database is not reachable right now.")
    monkeypatch.setattr(core, "get_analyst", unavailable)

    response, events = stream(client)

    assert response.status_code == 200          # the stream had started
    assert events == [{"type": "error", "status": 503, "detail": "The database is not reachable right now."}]
    assert analysis_slots.active == 0


def test_stream_hides_unexpected_errors(client, monkeypatch):
    def broken(_query, on_step=None):
        raise RuntimeError("secret internals")
    monkeypatch.setattr(main, "ask_data_analyst", broken)

    _, events = stream(client)

    assert events == [{"type": "error", "status": 500, "detail": "The analysis failed unexpectedly."}]
    assert analysis_slots.active == 0


def test_stream_checks_access_before_streaming(client, fake_agent, monkeypatch):
    _, db = fake_agent()
    monkeypatch.setattr(settings, "API_KEYS", "key-1")

    response, _ = stream(client)

    assert response.status_code == 401
    assert db.executed == []
    assert stream(client, headers={"X-API-Key": "key-1"})[0].status_code == 200


def test_stream_validates_the_question(client, fake_agent):
    fake_agent()
    assert stream(client, query="   ")[0].status_code == 400
    assert stream(client, query="x" * 1001)[0].status_code == 422


def test_stream_shares_the_concurrency_cap(client, fake_agent, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CONCURRENT_ANALYSES", 1)
    fake_agent()
    started, release = threading.Event(), threading.Event()

    class SlowExecutor:
        def invoke(self, _inputs, config=None):
            started.set()
            release.wait(5)
            return {"output": "done", "intermediate_steps": []}

    core._analyst = core.Analyst(db=FakeDB(), executor=SlowExecutor())
    first = {}
    thread = threading.Thread(target=lambda: first.update(response=stream(client)))
    thread.start()
    assert started.wait(5)

    busy_plain = client.post("/analyze", json={"query": "q"})
    busy_stream, _ = stream(client)
    release.set()
    thread.join(5)

    assert busy_plain.status_code == 429
    assert busy_stream.status_code == 429
    assert first["response"][1][-1]["type"] == "result"
    assert analysis_slots.active == 0


def test_stream_sends_keep_alives_while_the_model_is_slow(client, fake_agent, monkeypatch):
    monkeypatch.setattr(main, "_STREAM_HEARTBEAT_SECONDS", 0.05)
    release = threading.Event()

    class SlowExecutor:
        def invoke(self, _inputs, config=None):
            release.wait(0.3)
            return {"output": "done", "intermediate_steps": []}

    core._analyst = core.Analyst(db=FakeDB(), executor=SlowExecutor())

    response, events = stream(client)

    assert ": keep-alive" in response.text
    assert events[-1]["type"] == "result"


# ── StepReporter ─────────────────────────────────────────────────────────────

def test_step_reporter_labels_and_details():
    seen = []
    reporter = StepReporter(seen.append)

    reporter.on_agent_action(AgentAction(tool="get_current_system_date", tool_input="", log=""))
    reporter.on_tool_end("2026-12-10")
    reporter.on_agent_action(AgentAction(tool="sql_db_query", tool_input={"query": " SELECT 1 "}, log=""))
    reporter.on_tool_end("Error: boom")
    reporter.on_agent_action(AgentAction(tool="some_new_tool", tool_input="x", log=""))

    assert seen == [
        {"type": "step", "tool": "get_current_system_date", "label": "Checking today's date"},
        {"type": "step", "tool": "sql_db_query", "label": "Running SQL", "detail": "SELECT 1"},
        {"type": "step_error", "tool": "sql_db_query", "detail": "Error: boom"},
        {"type": "step", "tool": "some_new_tool", "label": "Using some_new_tool"},
    ]


def test_plain_endpoint_does_not_install_callbacks(client, fake_agent):
    calls = []

    class RecordingExecutor(FakeExecutor):
        def invoke(self, inputs, config=None):
            calls.append(config)
            return super().invoke(inputs, config)

    fake_agent(executor=RecordingExecutor(output="ok"))
    client.post("/analyze", json={"query": "q"})

    assert calls == [None]
