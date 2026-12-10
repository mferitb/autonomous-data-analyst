import asyncio
import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent.core import (
    AgentUnavailableError,
    ask_data_analyst,
    check_database,
    check_llm,
    get_analyst,
)
from app.config import settings
from app.security import analysis_slots, enforce_rate_limit

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app")

# ── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR     = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# ── Lifespan ─────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Warm up the agent, but never block startup on it: if Postgres is not ready
    # yet, the agent is built on the first request instead.
    if not settings.api_keys:
        logger.warning(
            "API_KEYS is not set: /analyze accepts requests without an API key. "
            "Set API_KEYS before exposing this server beyond your own machine."
        )
    try:
        await run_in_threadpool(get_analyst)
    except AgentUnavailableError as e:
        logger.warning("Agent not ready at startup (%s); will retry on first request.", e)
    yield

# ── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(
    lifespan=lifespan,
    title="Autonomous Data Analyst",
    description="An AI agent that translates natural language queries into SQL and returns structured JSON results.",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
)

# Serve /static/* files from frontend/static/
app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "static"), name="static")

# ── Data Models ──────────────────────────────────────────────────────────────

MAX_QUERY_LENGTH = 1000

class QueryRequest(BaseModel):
    query: str = Field(max_length=MAX_QUERY_LENGTH, description="The question, in plain language.")

class QueryResponse(BaseModel):
    """
    Structured JSON response returned by the AI agent.

    Only `answer` is written by the LLM; every other field comes from executing
    the agent's SQL against the database.
    """
    answer: str
    sql_used: Optional[str] = None
    columns: List[str] = Field(default_factory=list)
    row_count: int = 0
    data: List[Dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False

# ── Swagger CSS ──────────────────────────────────────────────────────────────

SWAGGER_CSS = """
<style>
  body { font-family: Inter, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif !important; background: linear-gradient(160deg, #f5f9ff 0%, #e3f2fd 100%) !important; background-attachment: fixed !important; }
  .swagger-ui .topbar { display: none !important; }
  .swagger-back-btn { position: absolute; top: 1.5rem; left: 1.5rem; text-decoration: none; font-size: 0.9rem; font-weight: 600; color: #1565c0; background: white; padding: 0.5rem 1rem; border-radius: 8px; box-shadow: 0 2px 8px rgba(21,101,192,.1); z-index: 100; transition: transform 0.2s, box-shadow 0.2s; }
  .swagger-back-btn:hover { transform: translateY(-2px); box-shadow: 0 4px 12px rgba(21,101,192,.2); }
  .swagger-ui .info { margin: 2rem 0 1.5rem !important; }
  .swagger-ui .info .title { color: #0d2b5e !important; font-weight: 800 !important; font-size: 2rem !important; }
  .swagger-ui .info .description p { color: #4a6fa5 !important; }
  .swagger-ui .scheme-container { background: white !important; border: 1px solid #cce0f5 !important; border-radius: 12px !important; box-shadow: 0 2px 12px rgba(21,101,192,.08) !important; padding: 1rem 1.5rem !important; }
  .swagger-ui .opblock { border-radius: 12px !important; box-shadow: 0 2px 10px rgba(21,101,192,.06) !important; margin-bottom: 1rem !important; overflow: hidden !important; }
  .swagger-ui .opblock:hover { box-shadow: 0 6px 24px rgba(21,101,192,.14) !important; }
  .swagger-ui .opblock.opblock-post { border-color: #1565c0 !important; background: rgba(21,101,192,.04) !important; }
  .swagger-ui .opblock.opblock-post .opblock-summary-method { background: linear-gradient(135deg, #1565c0, #1976d2) !important; font-weight: 700 !important; }
  .swagger-ui .opblock.opblock-get { border-color: #03a9f4 !important; background: rgba(3,169,244,.04) !important; }
  .swagger-ui .opblock.opblock-get .opblock-summary-method { background: linear-gradient(135deg, #0288d1, #03a9f4) !important; font-weight: 700 !important; }
  .swagger-ui .btn.execute { background: linear-gradient(135deg, #1565c0, #0d2b5e) !important; color: white !important; border: none !important; border-radius: 8px !important; font-weight: 600 !important; box-shadow: 0 4px 14px rgba(21,101,192,.3) !important; }
  .swagger-ui .btn.execute:hover { transform: translateY(-1px) !important; box-shadow: 0 6px 20px rgba(21,101,192,.42) !important; }
  .swagger-ui .btn.try-out__btn { border-color: #1565c0 !important; color: #1565c0 !important; border-radius: 8px !important; font-weight: 500 !important; }
  .swagger-ui .btn.try-out__btn:hover { background: #e3f2fd !important; }
  .swagger-ui input[type=text], .swagger-ui textarea, .swagger-ui select { border: 2px solid #cce0f5 !important; border-radius: 8px !important; }
  .swagger-ui input[type=text]:focus, .swagger-ui textarea:focus { border-color: #42a5f5 !important; box-shadow: 0 0 0 3px rgba(66,165,245,.18) !important; outline: none !important; }
  .swagger-ui section.models { background: white !important; border: 1px solid #cce0f5 !important; border-radius: 12px !important; overflow: hidden !important; }
  .swagger-ui section.models h4 { color: #0d2b5e !important; font-weight: 700 !important; }
  ::-webkit-scrollbar { width: 8px; }
  ::-webkit-scrollbar-track { background: #e3f2fd; }
  ::-webkit-scrollbar-thumb { background: #90caf9; border-radius: 4px; }
  ::-webkit-scrollbar-thumb:hover { background: #1976d2; }
</style>
"""

# ── Page Routes ──────────────────────────────────────────────────────────────

@app.get("/", response_class=FileResponse, include_in_schema=False)
async def landing_page():
    """Serve the landing page."""
    return FileResponse(FRONTEND_DIR / "index.html")

@app.get("/ui", response_class=FileResponse, include_in_schema=False)
async def interactive_ui():
    """Serve the interactive query UI."""
    return FileResponse(FRONTEND_DIR / "ui.html")

@app.get("/docs", response_class=HTMLResponse, include_in_schema=False)
async def custom_swagger_ui():
    """Serve the custom-themed Swagger UI."""
    base_html = get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=app.title + " — API Reference",
        swagger_favicon_url="https://fastapi.tiangolo.com/img/favicon.png",
    )
    html_str = base_html.body.decode("utf-8").replace("</head>", f"{SWAGGER_CSS}</head>")
    html_str = html_str.replace("<body>", "<body>\n<a class='swagger-back-btn' href='/'>← Back to Home</a>")
    return HTMLResponse(html_str)

# ── API Endpoints ────────────────────────────────────────────────────────────

@app.get("/health", tags=["System"])
def health_check():
    """
    Readiness check of the API and the services it depends on.

    Returns 200 with `"status": "healthy"` when the database and the Ollama
    model are both reachable, otherwise 503 with `"status": "degraded"` and the
    failing check(s) described in `checks`.
    """
    checks = {
        "database": check_database() or "ok",
        "llm": check_llm() or "ok",
    }
    healthy = all(value == "ok" for value in checks.values())
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "healthy" if healthy else "degraded", "checks": checks},
    )

@app.post(
    "/analyze",
    response_model=QueryResponse,
    tags=["Analysis"],
    responses={
        401: {"description": "API keys are configured and the X-API-Key header is missing or wrong"},
        429: {"description": "Rate limit reached, or too many questions in progress (see Retry-After)"},
        503: {"description": "The database or Ollama is not reachable"},
    },
)
def analyze_data(request: QueryRequest, _client: str = Depends(enforce_rate_limit)):
    """
    Accepts a natural language query, forwards it to the AI agent,
    and returns a structured JSON response with:
    - **answer**: plain English summary written by the agent
    - **sql_used**: the exact SQL query that was executed
    - **columns**: column names of the result, in order
    - **row_count**: total number of rows the query returned
    - **data**: result rows as dictionaries (at most `MAX_RESULT_ROWS`, default 100)
    - **truncated**: true when `data` holds fewer rows than `row_count`

    When the server sets `API_KEYS`, send one of them in the `X-API-Key` header.
    Each client may ask `RATE_LIMIT_PER_MINUTE` questions per minute, and at most
    `MAX_CONCURRENT_ANALYSES` questions are processed at the same time.
    """
    if not request.query.strip():
        raise HTTPException(status_code=400, detail="The query string cannot be empty.")

    with analysis_slots.slot(settings.MAX_CONCURRENT_ANALYSES):
        try:
            return QueryResponse(**ask_data_analyst(request.query))
        except AgentUnavailableError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e


# ── Streaming variant ────────────────────────────────────────────────────────

_STREAM_HEARTBEAT_SECONDS = 15


def _sse(event: Dict[str, Any]) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


@app.post(
    "/analyze/stream",
    tags=["Analysis"],
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-sent events: `step`, `step_error`, then one `result` or `error`",
            "content": {"text/event-stream": {}},
        },
        401: {"description": "API keys are configured and the X-API-Key header is missing or wrong"},
        429: {"description": "Rate limit reached, or too many questions in progress (see Retry-After)"},
    },
)
async def analyze_data_stream(request: QueryRequest, _client: str = Depends(enforce_rate_limit)):
    """
    Same as `/analyze`, but streams the agent's progress as server-sent events
    while it works:

    - `step`: `{"tool", "label", "detail"?}` each time the agent uses a tool
      (`detail` holds the SQL or the table names)
    - `step_error`: `{"tool", "detail"}` when that tool returned an error
      (for example a query the read-only guard rejected); the agent then retries
    - `result`: `{"result": <the /analyze response>}`, the last event on success
    - `error`: `{"status", "detail"}`, the last event on failure
      (`503` when the database or Ollama is not reachable)

    Authentication, the rate limit and the concurrency cap work as for `/analyze`
    and are answered with plain HTTP errors before the stream starts.
    """
    if not request.query.strip():
        raise HTTPException(status_code=400, detail="The query string cannot be empty.")

    analysis_slots.acquire(settings.MAX_CONCURRENT_ANALYSES)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def emit(event: Optional[Dict[str, Any]]) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass   # the event loop is gone (server shutting down)

    def work() -> None:
        # Runs in its own thread: the agent is synchronous and slow. The slot is
        # released when the agent finishes, even if the client has disconnected.
        try:
            result = QueryResponse(**ask_data_analyst(request.query, on_step=emit))
            emit({"type": "result", "result": result.model_dump()})
        except AgentUnavailableError as e:
            emit({"type": "error", "status": 503, "detail": str(e)})
        except Exception:
            logger.exception("Streaming analysis failed for query: %r", request.query)
            emit({"type": "error", "status": 500, "detail": "The analysis failed unexpectedly."})
        finally:
            analysis_slots.release()
            emit(None)

    threading.Thread(target=work, name="analysis", daemon=True).start()

    async def events():
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), _STREAM_HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"   # SSE comment: keeps proxies from closing an idle stream
                continue
            if event is None:
                return
            yield _sse(event)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
