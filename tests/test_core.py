import httpx
import ollama
import pytest

import app.agent.core as core
from app.agent.core import AgentUnavailableError
from app.config import settings
from tests.conftest import FakeExecutor


class TestAnswerText:
    def test_plain_text_is_kept(self):
        assert core._answer_text("  Gaming Laptop made the most revenue.\n") == "Gaming Laptop made the most revenue."

    def test_json_answer_keeps_only_the_summary(self):
        raw = '```json\n{"answer": "There are 5 sales.", "data": [{"n": 999}]}\n```'
        assert core._answer_text(raw) == "There are 5 sales."

    @pytest.mark.parametrize("raw", ["", "   ", "Agent stopped due to iteration limit or time limit."])
    def test_limits_and_empty_output(self, raw):
        assert core._answer_text(raw) == core._LIMIT_MESSAGE

    def test_parsing_error(self):
        assert core._answer_text("Could not parse LLM output: blah") == core._FORMAT_MESSAGE


def test_extract_json_handles_nested_objects():
    text = 'Final: {"answer": "x", "data": [{"a": 1}, {"a": 2}]} done'
    assert core._extract_json(text) == {"answer": "x", "data": [{"a": 1}, {"a": 2}]}


def test_extract_json_returns_none_without_json():
    assert core._extract_json("no json here") is None


class TestLlmUnavailableReason:
    def test_missing_model(self):
        error = ollama.ResponseError("model 'llama3.1' not found", 404)
        assert "ollama pull" in core._llm_unavailable_reason(error)

    def test_connection_error_found_in_cause_chain(self):
        try:
            try:
                raise httpx.ConnectError("refused")
            except httpx.ConnectError as inner:
                raise RuntimeError("wrapped") from inner
        except RuntimeError as outer:
            assert "not reachable" in core._llm_unavailable_reason(outer)

    def test_other_errors_are_not_availability_problems(self):
        assert core._llm_unavailable_reason(ValueError("bad output")) is None
        assert core._llm_unavailable_reason(ollama.ResponseError("server error", 500)) is None


@pytest.mark.parametrize(
    "installed, wanted, matches",
    [
        ("llama3.1:latest", "llama3.1", True),
        ("llama3.1", "llama3.1", True),
        ("llama3.1:8b", "llama3.1:8b", True),
        ("llama3.1:8b", "llama3.1", False),
        ("llama3", "llama3.1", False),
    ],
)
def test_model_matches(installed, wanted, matches):
    assert core._model_matches(installed, wanted) is matches


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_check_llm_ok(monkeypatch):
    monkeypatch.setattr(core.settings, "OLLAMA_MODEL", "llama3.1")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse({"models": [{"name": "llama3.1:latest"}]}))
    assert core.check_llm() is None


def test_check_llm_model_not_pulled(monkeypatch):
    monkeypatch.setattr(core.settings, "OLLAMA_MODEL", "llama3.1")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse({"models": [{"name": "mistral:latest"}]}))
    assert "not pulled" in core.check_llm()


def test_check_llm_unreachable(monkeypatch):
    def refuse(*_a, **_k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "get", refuse)
    assert core.check_llm() == "unreachable"


def test_get_analyst_raises_until_database_is_reachable_then_caches(monkeypatch):
    attempts = []

    def flaky_database():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("connection refused")
        return object()

    monkeypatch.setattr(core, "build_database", flaky_database)
    monkeypatch.setattr(core, "build_llm", lambda: object())
    monkeypatch.setattr(core, "build_executor", lambda llm, db: "executor")

    with pytest.raises(AgentUnavailableError):
        core.get_analyst()

    first = core.get_analyst()          # database is back: built now
    assert first.executor == "executor"
    assert core.get_analyst() is first  # and reused afterwards
    assert len(attempts) == 2


_STOPPED = "Agent stopped due to iteration limit or time limit."


def test_time_limit_is_told_apart_from_the_step_limit(fake_agent, monkeypatch):
    fake_agent(executor=FakeExecutor(output=_STOPPED))

    monkeypatch.setattr(settings, "AGENT_MAX_EXECUTION_TIME", 0.0)
    answer = core.ask_data_analyst("total sales this month?")["answer"]
    assert "ran out of time" in answer and "AGENT_MAX_EXECUTION_TIME" in answer

    monkeypatch.setattr(settings, "AGENT_MAX_EXECUTION_TIME", 3600.0)
    assert core.ask_data_analyst("total sales this month?")["answer"] == core._LIMIT_MESSAGE


def test_prompt_tells_the_model_the_sql_dialect():
    # Without it Llama falls back to MySQL functions such as MONTH(), which fail
    assert "PostgreSQL" in core.SYSTEM_PREFIX
    assert "{" not in core.SYSTEM_PREFIX  # it is part of a PromptTemplate
