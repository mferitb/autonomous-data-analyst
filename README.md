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
- Ensure you have pulled your preferred model in Ollama (e.g., `ollama run llama3`).

### Installation & Deployment

1. **Clone the repository:**
   ```bash
   git clone https://github.com/yourusername/autonomous-data-analyst.git
   cd autonomous-data-analyst
   ```

2. **Start the containers:**
   ```bash
   docker-compose up -d
   ```
   *This command will spin up the PostgreSQL database and the FastAPI application.*

3. **Access the Application:**
   - **Landing Page:** [http://localhost:8000/](http://localhost:8000/)
   - **Query UI:** [http://localhost:8000/ui](http://localhost:8000/ui)
   - **API Documentation (Swagger):** [http://localhost:8000/docs](http://localhost:8000/docs)

---

## 💡 How It Works

1. You submit a query via the UI (e.g., *"What were the top selling products last month?"*).
2. The FastAPI backend receives the request and passes it to the LangChain SQL Agent.
3. The Agent analyzes your PostgreSQL database schema, constructs a valid SQL query, and safely executes it.
4. The Agent then formulates a plain-English answer based on the SQL results.
5. The backend takes the last SQL query the agent successfully ran and executes it itself, so `sql_used`, `columns`, `row_count` and `data` are always real database results, never text typed by the LLM. Only `answer` is written by the model.
6. A structured JSON response is sent back to the frontend containing all details (at most `MAX_RESULT_ROWS` rows, default 100; `truncated` tells you when there were more).

---

## 🛡️ Security & Privacy

Since this project relies on **Ollama**, no external API requests are made to third-party providers like OpenAI or Anthropic. Your database schema and data remain **100% local and private**.

### Read-only database access

The AI agent can never change your data. Three independent layers enforce this:

1. **Database role:** the agent connects as `analyst_readonly` (created by [`database/readonly_role.sh`](database/readonly_role.sh)), which only has `CONNECT`, `USAGE` and `SELECT` rights. The admin password is never given to the API container.
2. **Session settings:** every connection runs with `default_transaction_read_only=on` and a `statement_timeout` (15 s by default, `SQL_STATEMENT_TIMEOUT_MS`).
3. **SQL guard:** [`app/agent/sql_guard.py`](app/agent/sql_guard.py) parses each query with `sqlglot` and rejects anything other than a single `SELECT` (writes, DDL, `SET`, `COPY`, `SELECT ... INTO`, `FOR UPDATE`, side-effect functions such as `pg_sleep`).

Credentials are read from a `.env` file; copy [`.env.example`](.env.example) and change the passwords.

> **Upgrading an existing installation:** Postgres runs the init scripts only when its data directory is empty. To create the read-only role on an existing setup, recreate the database volume (this deletes its data): `docker compose down -v && docker compose up -d`.

*(Note: Never commit your `.env` file containing database credentials to a public repository).*

---

## 📄 License

This project is open-source and available under the MIT License.
