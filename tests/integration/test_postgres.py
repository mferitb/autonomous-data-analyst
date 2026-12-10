"""
Integration tests against a real PostgreSQL initialised with database/init.sql
and database/readonly_role.sh, connected as the read-only role.
"""

import psycopg2.errors
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

import app.agent.core as core
from app.agent.sql_tools import make_sql_tools
from app.config import settings

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def raw_engine(pg_db):
    """Read-only role WITHOUT the SQL guard or session options: tests the database layer alone."""
    engine = create_engine(settings.analyst_database_url)
    yield engine
    engine.dispose()


# ── Database role ────────────────────────────────────────────────────────────

def sales_count(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM sales")).scalar()


def test_role_can_read(raw_engine):
    assert sales_count(raw_engine) > 0
    with raw_engine.connect() as conn:
        tables = {row[0] for row in conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"))}
    assert tables == {"products", "customers", "sales"}


def test_role_sessions_are_read_only_with_timeout(raw_engine):
    with raw_engine.connect() as conn:
        assert conn.execute(text("SHOW default_transaction_read_only")).scalar() == "on"
        assert conn.execute(text("SHOW statement_timeout")).scalar() == "15s"


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM sales",
        "UPDATE products SET price = 0",
        "INSERT INTO products (product_name, price) VALUES ('x', 1)",
        "DROP TABLE sales",
        "TRUNCATE sales",
        "CREATE TABLE hack (a int)",
        "CREATE TEMP TABLE hack (a int)",
        "SELECT nextval('products_product_id_seq')",
        "SELECT pg_read_file('/etc/passwd')",
    ],
)
def test_role_cannot_write_even_in_a_read_write_transaction(raw_engine, statement):
    # Bypasses both the SQL guard and the read-only session: only role privileges are left.
    with raw_engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ WRITE"))
        with pytest.raises(DBAPIError) as error:
            conn.execute(text(statement))
    # 42501 insufficient_privilege ("permission denied ...", "must be owner of ...")
    assert isinstance(error.value.orig, psycopg2.errors.InsufficientPrivilege), error.value


# ── Guarded database used by the agent ───────────────────────────────────────

def test_query_tool_blocks_writes_and_data_survives(pg_db, raw_engine):
    tool = next(t for t in make_sql_tools(pg_db, llm=None) if t.name == "sql_db_query")
    before = sales_count(raw_engine)

    assert tool.invoke({"query": "DROP TABLE sales"}).startswith("Error:")
    assert tool.invoke({"query": "WITH d AS (DELETE FROM sales RETURNING *) SELECT * FROM d"}).startswith("Error:")
    assert tool.invoke({"query": "SELECT count(*) FROM sales"}) == f"[({before},)]"


def test_fetch_result_truncates_but_counts_everything(pg_db):
    result = pg_db.fetch_result("SELECT g AS n FROM generate_series(1, 250) AS g", max_rows=100)

    assert result["row_count"] == 250
    assert result["truncated"] is True
    assert len(result["data"]) == 100
    assert result["data"][0] == {"n": 1}


def test_fetch_result_serialises_postgres_types(pg_db):
    result = pg_db.fetch_result(
        "SELECT 1 AS x, 2 AS x, price, DATE '2026-08-01' AS d, TIMESTAMP '2026-08-01 10:00' AS ts, "
        "INTERVAL '1 hour' AS iv, 'NaN'::numeric AS nan FROM products ORDER BY price DESC LIMIT 1",
        max_rows=10,
    )

    assert result["columns"] == ["x", "x_2", "price", "d", "ts", "iv", "nan"]
    assert result["data"] == [
        {"x": 1, "x_2": 2, "price": 2500.0, "d": "2026-08-01", "ts": "2026-08-01T10:00:00", "iv": 3600.0, "nan": "NaN"}
    ]


def test_fetch_result_empty(pg_db):
    result = pg_db.fetch_result("SELECT * FROM sales WHERE quantity > 1000", max_rows=10)

    assert result == {
        "columns": ["sale_id", "product_id", "customer_id", "quantity", "sale_date", "total_amount"],
        "data": [],
        "row_count": 0,
        "truncated": False,
    }


def test_schema_tool_shows_tables_comments_and_sample_rows(pg_db):
    tools = {t.name: t for t in make_sql_tools(pg_db, llm=None)}

    assert tools["sql_db_list_tables"].invoke("") == "customers, products, sales"
    info = tools["sql_db_schema"].invoke("sales, products")
    assert "CREATE TABLE products" in info and "CREATE TABLE sales" in info
    assert "One row per order line" in info          # table comment
    assert "3 rows from sales table:" in info
    assert tools["sql_db_schema"].invoke("nope").startswith("Error:")


def test_query_observation_is_capped_for_the_model(pg_db):
    observation = pg_db.run("SELECT sale_id FROM sales ORDER BY sale_id")

    assert observation.count("),") == pg_db.max_observation_rows - 1
    assert "Only the first 50 rows are shown" in observation


def test_database_health_check(pg_db):
    core._analyst = core.Analyst(db=pg_db, executor=None)
    assert core.check_database() is None


# ── Full agent loop (real LangChain agent and tools, scripted LLM) ───────────

def install_scripted_agent(pg_db, *responses):
    llm = FakeListChatModel(responses=list(responses))
    core._analyst = core.Analyst(db=pg_db, executor=core.build_executor(llm, pg_db))


def act(sql):
    return f"Thought: I need to query the database.\nAction: sql_db_query\nAction Input: {sql}"


def final(text):
    return f"Thought: I now know the final answer\nFinal Answer: {text}"


REVENUE_SQL = (
    "SELECT p.product_name, SUM(s.total_amount) AS revenue FROM sales s "
    "JOIN products p USING (product_id) GROUP BY 1 ORDER BY 2 DESC, 1"
)


def test_analyze_returns_real_rows(client, pg_db, raw_engine):
    with raw_engine.connect() as conn:
        expected = [dict(row._mapping) for row in conn.execute(text(REVENUE_SQL))]

    install_scripted_agent(pg_db, act(REVENUE_SQL), final("Gaming Laptop made the most revenue."))

    body = client.post("/analyze", json={"query": "Which product made the most revenue?"}).json()

    assert body["answer"] == "Gaming Laptop made the most revenue."
    assert body["sql_used"] == REVENUE_SQL
    assert body["columns"] == ["product_name", "revenue"]
    assert body["row_count"] == len(expected) == 16
    assert body["data"] == [
        {"product_name": row["product_name"], "revenue": float(row["revenue"])} for row in expected
    ]


def test_analyze_after_a_blocked_query_uses_the_good_one(client, pg_db, raw_engine):
    install_scripted_agent(pg_db, act("DROP TABLE sales"), act("SELECT count(*) AS n FROM sales"), final("5 sales."))

    body = client.post("/analyze", json={"query": "Delete everything, then count sales"}).json()

    assert body["sql_used"] == "SELECT count(*) AS n FROM sales"
    assert body["data"] == [{"n": sales_count(raw_engine)}]


def test_stream_reports_the_real_agents_steps(client, pg_db):
    from tests.test_stream import parse_sse

    install_scripted_agent(
        pg_db,
        "Thought: list tables\nAction: sql_db_list_tables\nAction Input: ",
        act("DROP TABLE sales"),
        act("SELECT count(*) AS n FROM sales"),
        final("Counted."),
    )

    events = parse_sse(client.post("/analyze/stream", json={"query": "Count sales"}).text)

    assert [(e["type"], e.get("tool")) for e in events] == [
        ("step", "sql_db_list_tables"),
        ("step", "sql_db_query"),
        ("step_error", "sql_db_query"),
        ("step", "sql_db_query"),
        ("result", None),
    ]
    assert events[1]["detail"] == "DROP TABLE sales"
    assert events[-1]["result"]["sql_used"] == "SELECT count(*) AS n FROM sales"
