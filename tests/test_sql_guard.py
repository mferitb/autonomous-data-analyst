import pytest
from langchain_community.tools.sql_database.tool import QuerySQLDatabaseTool
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from app.agent.sql_guard import ReadOnlySQLDatabase, UnsafeQueryError, validate_read_only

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
    # LangChain's query tool only turns SQLAlchemyError into an "Error: ..." observation.
    assert issubclass(UnsafeQueryError, SQLAlchemyError)


@pytest.fixture
def sqlite_db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE products (id INTEGER, name TEXT)"))
        conn.execute(text("INSERT INTO products VALUES (1, 'a'), (2, 'b')"))
    return ReadOnlySQLDatabase(engine)


def test_query_tool_returns_error_for_blocked_sql_and_keeps_data(sqlite_db):
    tool = QuerySQLDatabaseTool(db=sqlite_db)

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
