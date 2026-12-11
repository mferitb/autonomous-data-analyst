import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from app.agent.sql_guard import ReadOnlySQLDatabase, UnsafeQueryError, validate_read_only
from app.agent.sql_tools import make_sql_tools

ALLOWED = [
    "SELECT * FROM products",
    "SELECT * FROM products;",
    "select p.product_name, sum(s.total_amount) from sales s join products p using(product_id) group by 1 order by 2 desc limit 5",
    "WITH t AS (SELECT * FROM sales) SELECT count(*) FROM t",
    "SELECT category FROM products UNION SELECT 'x'",
    "SELECT date_trunc('month', sale_date), avg(total_amount) FROM sales "
    "WHERE sale_date >= now() - interval '30 days' GROUP BY 1",
    "SELECT sale_date::text FROM sales",
    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
]

BLOCKED = [
    "DROP TABLE products",
    "DELETE FROM sales",
    "UPDATE products SET price = 0",
    "INSERT INTO products (product_name, price) VALUES ('x', 1)",
    "SELECT 1; DROP TABLE sales",
    "TRUNCATE sales",
    "SET default_transaction_read_only = off",
    "WITH d AS (DELETE FROM sales RETURNING *) SELECT * FROM d",
    "SELECT * INTO backup FROM products",
    "SELECT * FROM products FOR UPDATE",
    "SELECT pg_sleep(100)",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT nextval('products_product_id_seq')",
    "COPY products TO '/tmp/x'",
    "CREATE TABLE x (a int)",
    "ALTER TABLE products ADD COLUMN y int",
    "GRANT ALL ON products TO public",
    "VACUUM",
    "CALL foo()",
    "",
    "   ",
    "not sql at all ((",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_read_only_queries_are_allowed(sql):
    validate_read_only(sql)


@pytest.mark.parametrize("sql", BLOCKED)
def test_unsafe_statements_are_blocked(sql):
    with pytest.raises(UnsafeQueryError):
        validate_read_only(sql)


def test_unsafe_query_error_is_reported_to_the_agent_not_raised():
    # The query tool turns SQLAlchemyError into an "Error: ..." observation.
    assert issubclass(UnsafeQueryError, SQLAlchemyError)


def query_tool(db):
    return next(t for t in make_sql_tools(db, llm=None) if t.name == "sql_db_query")


@pytest.fixture
def sqlite_db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE products (id INTEGER, name TEXT)"))
        conn.execute(text("INSERT INTO products VALUES (1, 'a'), (2, 'b')"))
    return ReadOnlySQLDatabase(engine)


def test_query_tool_returns_error_for_blocked_sql_and_keeps_data(sqlite_db):
    tool = query_tool(sqlite_db)

    assert tool.invoke({"query": "DROP TABLE products"}).startswith("Error: Only read-only SELECT")
    assert tool.invoke({"query": "SELECT count(*) FROM products"}) == "[(2,)]"


def test_fetch_result_is_validated_too(sqlite_db):
    with pytest.raises(UnsafeQueryError):
        sqlite_db.fetch_result("DELETE FROM products", max_rows=10)


def test_fetch_result_returns_columns_rows_and_total(sqlite_db):
    result = sqlite_db.fetch_result("SELECT id, name FROM products ORDER BY id", max_rows=1)

    assert result == {
        "columns": ["id", "name"],
        "data": [{"id": 1, "name": "a"}],
        "row_count": 2,
        "truncated": True,
    }


# ── Agent tools (SQLite stand-in) ────────────────────────────────────────────

def test_list_and_schema_tools(sqlite_db):
    tools = {t.name: t for t in make_sql_tools(sqlite_db, llm=None)}

    assert tools["sql_db_list_tables"].invoke("") == "products"
    info = tools["sql_db_schema"].invoke("products")
    assert "CREATE TABLE products" in info
    assert "3 rows from products table:\nid\tname\n1\ta\n2\tb" in info
    assert tools["sql_db_schema"].invoke("missing") == "Error: table_names {'missing'} not found in database"


def test_query_tool_formats_rows_and_caps_them(sqlite_db):
    sqlite_db.max_observation_rows = 1
    tool = query_tool(sqlite_db)

    assert tool.invoke({"query": "SELECT * FROM products WHERE id > 5"}) == ""
    capped = tool.invoke({"query": "SELECT id, name FROM products ORDER BY id"})
    assert capped.startswith("[(1, 'a')]\n(Only the first 1 rows are shown.")


def test_query_tool_shortens_long_text(sqlite_db):
    sqlite_db.max_string_length = 20
    result = query_tool(sqlite_db).invoke({"query": "SELECT 'one two three four five six seven' AS t"})
    assert result == "[('one two three...',)]"


def test_query_checker_asks_the_llm():
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    llm = FakeListChatModel(responses=["SELECT 1"])
    engine = create_engine("sqlite://")
    checker = next(t for t in make_sql_tools(ReadOnlySQLDatabase(engine), llm) if t.name == "sql_db_query_checker")

    assert checker.invoke({"query": "SELECT  1"}) == "SELECT 1"


def test_agent_prompt_lists_every_tool():
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.agent.core import SYSTEM_PREFIX
    from app.agent.sql_tools import create_sql_react_agent

    executor = create_sql_react_agent(
        FakeListChatModel(responses=["x"]), ReadOnlySQLDatabase(create_engine("sqlite://")), prefix=SYSTEM_PREFIX
    )
    assert {t.name for t in executor.tools} == {
        "sql_db_query", "sql_db_schema", "sql_db_list_tables", "sql_db_query_checker",
    }
