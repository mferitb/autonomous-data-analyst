import httpx
import pytest

import app.agent.core as core
import app.main as main
from tests.conftest import FakeDB, FakeExecutor, query_step


def analyze(client, query="How many sales are there?"):
    return client.post("/analyze", json={"query": query})


def test_data_comes_from_the_executed_query_not_from_the_llm(client, fake_agent):
    fabricated = '```json\n{"answer": "There are 5 sales.", "sql_used": "SELECT 999", "row_count": 42, "data": [{"n": 999}]}\n```'
    _, db = fake_agent(executor=FakeExecutor(output=fabricated, steps=[query_step("SELECT count(*) AS n FROM sales")]))

    response = analyze(client)

    assert response.status_code == 200
    assert response.json() == {
        "answer": "There are 5 sales.",
        "sql_used": "SELECT count(*) AS n FROM sales",
        "columns": ["n"],
        "row_count": 1,
        "data": [{"n": 5}],
        "truncated": False,
    }
    assert db.executed[0][0] == "SELECT count(*) AS n FROM sales"


def test_the_last_successful_query_is_used(client, fake_agent):
    steps = [
        query_step("SELECT 1"),
        query_step("SELECT count(*) AS n FROM sales"),
        query_step("DROP TABLE sales", "Error: Only read-only SELECT queries are allowed (got DROP)."),
    ]
    _, db = fake_agent(executor=FakeExecutor(output="5 sales.", steps=steps))

    assert analyze(client).json()["sql_used"] == "SELECT count(*) AS n FROM sales"
    assert [sql for sql, _ in db.executed] == ["SELECT count(*) AS n FROM sales"]


def test_max_result_rows_setting_is_passed_on(client, fake_agent, monkeypatch):
    monkeypatch.setattr(core.settings, "MAX_RESULT_ROWS", 7)
    _, db = fake_agent(executor=FakeExecutor(output="ok", steps=[query_step("SELECT 1")]))

    analyze(client)

    assert db.executed == [("SELECT 1", 7)]


def test_answer_without_any_query_has_no_data(client, fake_agent):
    fake_agent(executor=FakeExecutor(output="Today is 2026-12-10."))

    body = analyze(client).json()

    assert body["answer"] == "Today is 2026-12-10."
    assert body["sql_used"] is None and body["data"] == [] and body["row_count"] == 0


def test_rows_are_dropped_when_rerunning_the_query_fails(client, fake_agent):
    fake_agent(
        executor=FakeExecutor(output="5 sales.", steps=[query_step("SELECT 1")]),
        db=FakeDB(error=RuntimeError("connection lost")),
    )

    body = analyze(client).json()

    assert body["answer"] == "5 sales."
    assert body["sql_used"] is None and body["data"] == []


def test_internal_errors_are_not_leaked(client, fake_agent):
    fake_agent(executor=FakeExecutor(error=RuntimeError("password=secret host=db")))

    response = analyze(client)

    assert response.status_code == 200
    assert "secret" not in response.text
    assert response.json()["answer"] == "The agent ran into an internal error. Please try again."


def test_ollama_unreachable_is_503(client, fake_agent):
    fake_agent(executor=FakeExecutor(error=httpx.ConnectError("refused")))

    response = analyze(client)

    assert response.status_code == 503
    assert "not reachable" in response.json()["detail"]


def test_database_unreachable_is_503(client, monkeypatch):
    def no_database():
        raise OSError("could not connect to server: password=secret")
    monkeypatch.setattr(core, "build_database", no_database)

    response = analyze(client)

    assert response.status_code == 503
    assert response.json()["detail"] == "The database is not reachable right now."
    assert "secret" not in response.text


@pytest.mark.parametrize("payload, status", [({"query": "   "}, 400), ({}, 422), ({"query": 5}, 422)])
def test_invalid_requests(client, payload, status):
    assert client.post("/analyze", json=payload).status_code == status


def test_health_ok(client, monkeypatch):
    monkeypatch.setattr(main, "check_database", lambda: None)
    monkeypatch.setattr(main, "check_llm", lambda: None)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "checks": {"database": "ok", "llm": "ok"}}


def test_health_degraded(client, monkeypatch):
    monkeypatch.setattr(main, "check_database", lambda: None)
    monkeypatch.setattr(main, "check_llm", lambda: "model 'llama3.1' is not pulled")

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "checks": {"database": "ok", "llm": "model 'llama3.1' is not pulled"},
    }


@pytest.mark.parametrize("path", ["/", "/ui", "/docs", "/static/js/app.js", "/openapi.json"])
def test_pages_are_served(client, path):
    assert client.get(path).status_code == 200
