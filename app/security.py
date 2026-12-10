"""
Access control for the expensive /analyze endpoint: API keys, a per-client
rate limit and a cap on questions processed at the same time.

State is kept in memory, per process. That fits the single-worker uvicorn this
app runs with; several workers or replicas would each count separately.
"""

import hashlib
import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from fastapi import Depends, HTTPException, Request, Security
from fastapi.security import APIKeyHeader

from app.config import settings

logger = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"
api_key_header = APIKeyHeader(
    name=API_KEY_HEADER,
    auto_error=False,
    description="Required when the server sets API_KEYS.",
)


# ── Rate limiting ────────────────────────────────────────────────────────────

class RateLimiter:
    """Sliding-window limiter: at most `limit` hits per `window` seconds per key."""

    def __init__(self, window: float = 60.0, max_clients: int = 10_000,
                 clock: Callable[[], float] = time.monotonic):
        self.window = window
        self.max_clients = max_clients
        self.clock = clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until the next one is."""
        if limit <= 0:
            return None
        now = self.clock()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                self._evict_idle(now)
                hits = self._hits[key] = deque()
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= limit:
                return max(hits[0] + self.window - now, 0.0)
            hits.append(now)
            return None

    def _evict_idle(self, now: float) -> None:
        """Keep memory bounded: drop clients with no recent hits, then the oldest."""
        if len(self._hits) < self.max_clients:
            return
        for key in [k for k, h in self._hits.items() if not h or h[-1] <= now - self.window]:
            del self._hits[key]
        while len(self._hits) >= self.max_clients:
            oldest = min(self._hits, key=lambda k: self._hits[k][-1])
            del self._hits[oldest]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()


# ── Concurrency cap ──────────────────────────────────────────────────────────

class ConcurrencyLimiter:
    def __init__(self):
        self._active = 0
        self._lock = threading.Lock()

    def acquire(self, limit: int) -> None:
        """Take a slot, or raise 429 when `limit` analyses are already running."""
        with self._lock:
            if limit > 0 and self._active >= limit:
                raise HTTPException(
                    status_code=429,
                    detail="The analyst is busy with other questions. Please try again in a moment.",
                    headers={"Retry-After": "5"},
                )
            self._active += 1

    def release(self) -> None:
        with self._lock:
            self._active -= 1

    @contextmanager
    def slot(self, limit: int) -> Iterator[None]:
        self.acquire(limit)
        try:
            yield
        finally:
            self.release()

    @property
    def active(self) -> int:
        return self._active


analysis_slots = ConcurrencyLimiter()


# ── Dependencies ─────────────────────────────────────────────────────────────

def require_api_key(api_key: str | None = Security(api_key_header)) -> str | None:
    """Accept the request if no keys are configured, or if it carries a valid one."""
    keys = settings.api_keys
    if not keys:
        return None
    if api_key and any(secrets.compare_digest(api_key.encode(), key.encode()) for key in keys):
        return api_key
    raise HTTPException(
        status_code=401,
        detail=f"A valid API key is required in the {API_KEY_HEADER} header.",
        headers={"WWW-Authenticate": "ApiKey"},
    )


def client_id(request: Request, api_key: str | None) -> str:
    """Who to count a request against: the API key (hashed, never stored raw) or the IP."""
    if api_key:
        return "key:" + hashlib.sha256(api_key.encode()).hexdigest()[:16]
    return "ip:" + (request.client.host if request.client else "unknown")


def enforce_rate_limit(request: Request, api_key: str | None = Depends(require_api_key)) -> str:
    client = client_id(request, api_key)
    retry_after = rate_limiter.hit(client, settings.RATE_LIMIT_PER_MINUTE)
    if retry_after is not None:
        logger.info("Rate limit reached for %s", client)
        raise HTTPException(
            status_code=429,
            detail=(
                f"Too many questions: the limit is {settings.RATE_LIMIT_PER_MINUTE} per minute. "
                f"Try again in {int(retry_after) + 1} seconds."
            ),
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
    return client
