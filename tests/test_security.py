import threading

import pytest
from fastapi import HTTPException

from app.config import Settings, settings
from app.security import ConcurrencyLimiter, RateLimiter, analysis_slots
from tests.conftest import FakeExecutor, query_step


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ── RateLimiter ──────────────────────────────────────────────────────────────

def test_rate_limiter_allows_up_to_the_limit_then_reports_wait():
    clock = FakeClock()
    limiter = RateLimiter(window=60, clock=clock)

    assert [limiter.hit("a", 3) for _ in range(3)] == [None, None, None]
    clock.now += 20
    assert limiter.hit("a", 3) == pytest.approx(40)   # first hit expires at +60


def test_rate_limiter_window_slides():
    clock = FakeClock()
    limiter = RateLimiter(window=60, clock=clock)
    for _ in range(3):
        limiter.hit("a", 3)

    clock.now += 60
    assert limiter.hit("a", 3) is None


def test_rate_limiter_counts_clients_separately_and_zero_disables():
    limiter = RateLimiter(window=60, clock=FakeClock())
    assert limiter.hit("a", 1) is None
    assert limiter.hit("a", 1) is not None
    assert limiter.hit("b", 1) is None
    assert all(limiter.hit("c", 0) is None for _ in range(100))


def test_rate_limiter_memory_is_bounded():
    clock = FakeClock()
    limiter = RateLimiter(window=60, max_clients=100, clock=clock)
    for i in range(1000):
        clock.now += 0.001
        limiter.hit(f"client-{i}", 5)
    assert len(limiter._hits) <= 100


def test_concurrency_limiter_refuses_when_full_and_frees_slots():
    limiter = ConcurrencyLimiter()
    with limiter.slot(1):
        with pytest.raises(HTTPException) as error:
            with limiter.slot(1):
                pass
        assert error.value.status_code == 429
    assert limiter.active == 0
    with limiter.slot(1):   # free again
        pass


def test_concurrency_slot_is_released_on_errors():
    limiter = ConcurrencyLimiter()
    with pytest.raises(RuntimeError):
        with limiter.slot(1):
            raise RuntimeError("agent crashed")
    assert limiter.active == 0


def test_api_keys_setting_is_split_and_trimmed():
    assert Settings(_env_file=None, API_KEYS=" k1 , k2,,").api_keys == ["k1", "k2"]
    assert Settings(_env_file=None, API_KEYS="").api_keys == []


# ── /analyze access control ──────────────────────────────────────────────────

def ask(client, headers=None, query="How many sales?"):
    return client.post("/analyze", json={"query": query}, headers=headers or {})


@pytest.fixture
def agent(fake_agent):
    return fake_agent(executor=FakeExecutor(output="5 sales.", steps=[query_step("SELECT 1")]))


def test_no_keys_configured_means_open_access(client, agent):
    assert ask(client).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": ""}, {"Authorization": "Bearer key-1"}])
def test_missing_or_wrong_key_is_401(client, agent, monkeypatch, headers):
    monkeypatch.setattr(settings, "API_KEYS", "key-1,key-2")

    response = ask(client, headers)

    assert response.status_code == 401
    assert "X-API-Key" in response.json()["detail"]
    assert response.headers["WWW-Authenticate"] == "ApiKey"


@pytest.mark.parametrize("key", ["key-1", "key-2"])
def test_any_configured_key_is_accepted(client, agent, monkeypatch, key):
    monkeypatch.setattr(settings, "API_KEYS", "key-1, key-2")
    assert ask(client, {"X-API-Key": key}).status_code == 200


def test_rejected_requests_never_reach_the_agent(client, fake_agent, monkeypatch):
    monkeypatch.setattr(settings, "API_KEYS", "key-1")
    executor, db = fake_agent(executor=FakeExecutor(error=AssertionError("agent must not run")))

    assert ask(client).status_code == 401
    assert db.executed == []


def test_rate_limit_returns_429_with_retry_after(client, agent, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 3)

    statuses = [ask(client).status_code for _ in range(4)]

    assert statuses == [200, 200, 200, 429]
    limited = ask(client)
    assert int(limited.headers["Retry-After"]) > 0
    assert "3 per minute" in limited.json()["detail"]


def test_rate_limit_is_per_api_key(client, agent, monkeypatch):
    monkeypatch.setattr(settings, "API_KEYS", "key-1,key-2")
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 1)

    assert ask(client, {"X-API-Key": "key-1"}).status_code == 200
    assert ask(client, {"X-API-Key": "key-1"}).status_code == 429
    assert ask(client, {"X-API-Key": "key-2"}).status_code == 200


def test_invalid_keys_do_not_use_up_a_valid_clients_quota(client, agent, monkeypatch):
    monkeypatch.setattr(settings, "API_KEYS", "key-1")
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 1)

    for _ in range(5):
        assert ask(client, {"X-API-Key": "guess"}).status_code == 401
    assert ask(client, {"X-API-Key": "key-1"}).status_code == 200


def test_too_many_questions_at_once_is_429(client, fake_agent, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CONCURRENT_ANALYSES", 1)
    started, release = threading.Event(), threading.Event()

    class SlowExecutor:
        def invoke(self, _inputs):
            started.set()
            release.wait(5)
            return {"output": "done", "intermediate_steps": []}

    fake_agent(executor=SlowExecutor())
    first = {}
    thread = threading.Thread(target=lambda: first.update(response=ask(client)))
    thread.start()
    assert started.wait(5)

    second = ask(client)
    release.set()
    thread.join(5)

    assert second.status_code == 429
    assert second.headers["Retry-After"] == "5"
    assert first["response"].status_code == 200
    assert analysis_slots.active == 0


def test_query_length_is_limited(client, agent):
    assert ask(client, query="x" * 1000).status_code == 200
    assert ask(client, query="x" * 1001).status_code == 422
