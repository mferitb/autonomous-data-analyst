# 🧠 Autonomous Data Analyst

**Autonomous Data Analyst** is an AI-powered, 100% locally hosted tool that instantly translates plain English questions into precise SQL queries, executes them against your database, and returns the answers in structured JSON format — no SQL expertise required!

Built with modern AI and backend frameworks, it leverages local LLMs via Ollama to ensure complete data privacy while maintaining lightning-fast performance.

---

## ✨ Features

- **🗣️ Natural Language Queries:** Type your questions in plain English. The AI understands your intent and constructs the perfect SQL query.
- **⚡ Instant Execution:** Queries run directly against your PostgreSQL database in real-time, returning live data immediately.
- **🤖 100% Local LLM Support:** Powered entirely by Ollama (using models like Llama 3). No OpenAI keys required. Your data never leaves your machine.
- **📊 Structured JSON Responses:** Every query returns a clean JSON response containing a natural language summary, the exact SQL used, the row count, and the raw data rows.
- **📦 Fully Containerized:** Docker-first architecture. Spin up the entire API, UI, and Database stack with a single command.
- **🎨 Beautiful UI:** Comes with a sleek, interactive frontend to test and visualize your queries out-of-the-box.

---

## 🛠️ Technology Stack

- **Backend:** [FastAPI](https://fastapi.tiangolo.com/) (Python)
- **AI / Agent Framework:** [LangChain](https://www.langchain.com/) (with custom SQL Agents)
- **LLM Engine:** [Ollama](https://ollama.ai/)
- **Database:** PostgreSQL
- **Frontend:** HTML5, Vanilla CSS, JS (No complex build steps!)
- **Infrastructure:** Docker & Docker Compose

---

## 🚀 Getting Started

Getting the project up and running is incredibly simple thanks to Docker.

### Prerequisites
- [Docker](https://www.docker.com/) and Docker Compose installed.
- [Ollama](https://ollama.ai/) installed locally and running.
- Pull the model the agent uses (default `llama3.1`): `ollama pull llama3.1`.

### Installation & Deployment

1. **Clone the repository:**
   ```bash
   git clone https://github.com/mferitb/autonomous-data-analyst.git
   cd autonomous-data-analyst
   ```

2. **Start the containers:**
   ```bash
   docker compose up -d
   ```
   *This command will spin up the PostgreSQL database and the FastAPI application.*

   `docker compose up` also loads [`docker-compose.override.yml`](docker-compose.override.yml), the development settings: the server reloads on code changes and serves `app/` and `frontend/` straight from your checkout. For a production-style run without them:
   ```bash
   docker compose -f docker-compose.yml up -d --build
   ```

   No Ollama on the host? Run it in Docker as well, then point the API at it with `OLLAMA_BASE_URL=http://ollama:11434` in `.env`:
   ```bash
   docker compose --profile ollama up -d
   docker compose exec ollama ollama pull llama3.1
   ```

3. **Access the Application:**
   - **Landing Page:** [http://localhost:8000/](http://localhost:8000/)
   - **Query UI:** [http://localhost:8000/ui](http://localhost:8000/ui)
   - **API Documentation (Swagger):** [http://localhost:8000/docs](http://localhost:8000/docs)
   - **Health check:** [http://localhost:8000/health](http://localhost:8000/health) — `200` when the database and the Ollama model are reachable, `503` with the failing check otherwise.

The API starts even if Postgres or Ollama is not up yet: `/analyze` answers `503` with a clear message (for example *"Run: ollama pull llama3.1"*) and recovers on its own once the service is available.

### Configuration

All settings are environment variables (or entries in `.env`; see [`.env.example`](.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_MODEL` | `llama3.1` | Ollama model the agent uses |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Ollama address (use `http://localhost:11434` outside Docker) |
| `OLLAMA_TIMEOUT_SECONDS` | `120` | Timeout of one LLM call |
| `AGENT_MAX_ITERATIONS` / `AGENT_MAX_EXECUTION_TIME` | `20` / `120` | Limits of the agent loop |
| `AGENT_VERBOSE` | `false` | Log the agent's full reasoning trace (includes data) |
| `MAX_RESULT_ROWS` | `100` | Rows returned per answer |
| `SQL_STATEMENT_TIMEOUT_MS` | `15000` | Maximum run time of one SQL query |
| `ANALYST_DB_USER` / `ANALYST_DB_PASSWORD` | `analyst_readonly` / … | Read-only database account |
| `DB_HOST_PORT` | `5432` | Port the database container is published on (change it if a local PostgreSQL already uses 5432) |
| `API_KEYS` | *(empty)* | Comma-separated keys required in the `X-API-Key` header; empty = no authentication |
| `RATE_LIMIT_PER_MINUTE` | `10` | Questions per client (API key, or IP) per minute; `0` = unlimited |
| `MAX_CONCURRENT_ANALYSES` | `2` | Questions processed at the same time; more get `429` |

### Dependencies

Direct dependencies are pinned in [`requirements.txt`](requirements.txt), the full tested tree in [`constraints.txt`](constraints.txt). Install locally the same way the Docker image does:

```bash
pip install -r requirements.txt -c constraints.txt
```

### Running the tests

```bash
pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
ruff check .
pytest
```

Unit tests need no services: the agent, database and Ollama are replaced by fakes. Integration tests (`tests/integration`) run against a real PostgreSQL initialised with the project's scripts and are skipped when it is not reachable. To run them, start a throwaway database on another port and point the tests at it:

```bash
docker run -d --rm --name analyst_test_db -p 55432:5432 \
  -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=adminpassword -e POSTGRES_DB=analytics_db \
  -e ANALYST_DB_USER=analyst_readonly -e ANALYST_DB_PASSWORD=analystpassword \
  -v "$PWD/database/init.sql:/docker-entrypoint-initdb.d/01-init.sql:ro" \
  -v "$PWD/database/readonly_role.sh:/docker-entrypoint-initdb.d/02-readonly_role.sh:ro" \
  postgres:15-alpine

POSTGRES_HOST=localhost POSTGRES_PORT=55432 pytest
docker stop analyst_test_db
```

Environment variables override `.env`, so a local `.env` pointing at `db` does not interfere. Set `REQUIRE_DB=1` to make missing-database a failure instead of a skip.

[GitHub Actions](.github/workflows/ci.yml) runs lint, the full test suite against a PostgreSQL service (initialised with the same scripts) and a Docker image build on every push to `main` and every pull request.

---

## 💡 How It Works

1. You submit a query via the UI (e.g., *"What were the top selling products last month?"*).
2. The FastAPI backend receives the request and passes it to the LangChain SQL Agent.
3. The Agent analyzes your PostgreSQL database schema, constructs a valid SQL query, and safely executes it.
4. The Agent then formulates a plain-English answer based on the SQL results.
5. The backend takes the last SQL query the agent successfully ran and executes it itself, so `sql_used`, `columns`, `row_count` and `data` are always real database results, never text typed by the LLM. Only `answer` is written by the model.
6. A structured JSON response is sent back to the frontend containing all details (at most `MAX_RESULT_ROWS` rows, default 100; `truncated` tells you when there were more).

### Live progress

Local models can take a minute or more, so the query UI uses `POST /analyze/stream`, which takes the same request as `/analyze` but answers with [server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events) while the agent works:

```text
event: step
data: {"type": "step", "tool": "sql_db_query", "label": "Running SQL", "detail": "SELECT ..."}

event: step_error
data: {"type": "step_error", "tool": "sql_db_query", "detail": "Error: Only read-only SELECT queries are allowed (got DELETE)."}

event: result
data: {"type": "result", "result": { ...same body as /analyze... }}
```

The last event is either `result` or `error` (`{"status": 503, "detail": "..."}` when the database or Ollama is not reachable). API keys, the rate limit and the concurrency cap are checked before the stream starts and answered with ordinary `401` / `429` responses. Try it with `curl -N -X POST localhost:8000/analyze/stream -H "Content-Type: application/json" -d '{"query": "How many sales are there?"}'`.

### Sample data

[`database/init.sql`](database/init.sql) fills the database with a small electronics shop to ask questions about:

| Table | Rows | Columns |
|-------|------|---------|
| `products` | 16 | `product_name`, `category` (Electronics, Accessories, Audio, Furniture), `price`, `unit_cost` |
| `customers` | 80 | `customer_name`, `city`, `country`, `signup_date` |
| `sales` | 2,000 | `product_id`, `customer_id`, `quantity`, `sale_date`, `total_amount` |

Sales cover the 12 months before the database was created, so questions like *"What was the revenue this month?"* or *"Show revenue per month"* have answers. To load it into an existing setup, recreate the database volume: `docker compose down -v && docker compose up -d` (this deletes the current data).

---

## 🛡️ Security & Privacy

Since this project relies on **Ollama**, no external API requests are made to third-party providers like OpenAI or Anthropic. Your database schema and data remain **100% local and private**.

### Read-only database access

The AI agent can never change your data. Three independent layers enforce this:

1. **Database role:** the agent connects as `analyst_readonly` (created by [`database/readonly_role.sh`](database/readonly_role.sh)), which only has `CONNECT`, `USAGE` and `SELECT` rights. The admin password is never given to the API container.
2. **Session settings:** every connection runs with `default_transaction_read_only=on` and a `statement_timeout` (15 s by default, `SQL_STATEMENT_TIMEOUT_MS`).
3. **SQL guard:** [`app/agent/sql_guard.py`](app/agent/sql_guard.py) parses each query with `sqlglot` and rejects anything other than a single `SELECT` (writes, DDL, `SET`, `COPY`, `SELECT ... INTO`, `FOR UPDATE`, side-effect functions such as `pg_sleep`).

Credentials are read from a `.env` file; copy [`.env.example`](.env.example) and change the passwords.

### Access control

`/analyze` runs a local LLM and database queries, so it is protected against misuse:

- **API keys:** set `API_KEYS` (comma-separated) and clients must send one in the `X-API-Key` header; otherwise they get `401`. The query UI asks for the key when the server requires one and remembers it in the browser's local storage. Generate a key with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. With `API_KEYS` empty the API is open and logs a warning at startup.
- **Rate limit:** each client (its API key, or its IP address without keys) may ask `RATE_LIMIT_PER_MINUTE` questions per minute; beyond that the API answers `429` with a `Retry-After` header.
- **Concurrency cap:** at most `MAX_CONCURRENT_ANALYSES` questions run at the same time; extra requests get `429` instead of queueing behind a slow model.
- **Local-only ports:** `docker-compose.yml` publishes the API and Postgres on `127.0.0.1` only. Set `API_KEYS` (and real database passwords) before exposing them on a network.

Counters live in memory of the single API process. Behind a reverse proxy every request appears to come from the proxy's address, so use API keys there.

> **Upgrading an existing installation:** Postgres runs the init scripts only when its data directory is empty. To create the read-only role on an existing setup, recreate the database volume (this deletes its data): `docker compose down -v && docker compose up -d`.

*(Note: Never commit your `.env` file containing database credentials to a public repository).*

---

## 📄 License

This project is open-source and available under the [MIT License](LICENSE).

## 📸 Screenshots

<img width="973" height="708" alt="Ekran görüntüsü 2026-08-10 174416" src="https://github.com/user-attachments/assets/d876b0f1-a4d1-4caa-8f87-8453042943c7" />
<img width="1105" height="926" alt="Ekran görüntüsü 2026-08-10 174407" src="https://github.com/user-attachments/assets/b9058fd1-9356-4f03-b0fb-d50cc191e347" />
<img width="767" height="930" alt="Ekran görüntüsü 2026-08-10 174843" src="https://github.com/user-attachments/assets/82022d3a-a239-4cae-9468-c6e10c810234" />
<img width="1191" height="940" alt="Ekran görüntüsü 2026-08-10 174743" src="https://github.com/user-attachments/assets/97b73a24-2aaf-471a-8121-47b5b1370f18" />


