import datetime as dt
import decimal
import uuid

import pytest
from langchain_core.agents import AgentAction

from app.agent.results import last_successful_query, to_jsonable, unique_columns


def step(tool, tool_input, observation="ok"):
    return (AgentAction(tool=tool, tool_input=tool_input, log=""), observation)


class TestLastSuccessfulQuery:
    def test_returns_last_query_that_did_not_fail(self):
        steps = [
            step("sql_db_query", "SELECT 1"),
            step("sql_db_query", "SELECT 2"),
            step("sql_db_query", "DROP TABLE x", "Error: Only read-only SELECT queries are allowed"),
        ]
        assert last_successful_query(steps) == "SELECT 2"

    def test_ignores_other_tools(self):
        steps = [
            step("sql_db_query", "SELECT 1"),
            step("sql_db_schema", "sales"),
            step("sql_db_query_checker", "SELECT 99"),
            step("get_current_system_date", ""),
        ]
        assert last_successful_query(steps) == "SELECT 1"

    def test_accepts_dict_tool_input_and_strips_whitespace(self):
        assert last_successful_query([step("sql_db_query", {"query": "  SELECT 3\n"})]) == "SELECT 3"

    def test_empty_result_is_still_a_successful_query(self):
        assert last_successful_query([step("sql_db_query", "SELECT 1 WHERE false", "")]) == "SELECT 1 WHERE false"

    @pytest.mark.parametrize("steps", [None, [], [step("sql_db_query", "")], [step("sql_db_list_tables", "")]])
    def test_none_when_no_query_ran(self, steps):
        assert last_successful_query(steps) is None


def test_unique_columns_keeps_duplicates_apart():
    assert unique_columns(["count", "count", "x", "count", ""]) == ["count", "count_2", "x", "count_3", "column"]


def test_unique_columns_avoids_existing_suffix():
    assert unique_columns(["a", "a_2", "a"]) == ["a", "a_2", "a_3"]


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, None),
        (True, True),
        (7, 7),
        ("text", "text"),
        (1.5, 1.5),
        (float("nan"), "nan"),
        (float("inf"), "inf"),
        (decimal.Decimal("7500"), 7500),
        (decimal.Decimal("7500.00"), 7500.0),
        (decimal.Decimal("12.34"), 12.34),
        (decimal.Decimal("NaN"), "NaN"),
        (dt.date(2026, 8, 1), "2026-08-01"),
        (dt.datetime(2026, 8, 1, 10, 0), "2026-08-01T10:00:00"),
        (dt.time(9, 30), "09:30:00"),
        (dt.timedelta(hours=1), 3600.0),
        (uuid.UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        (b"\x00\x01", "<binary 2 bytes>"),
        (memoryview(b"abc"), "<binary 3 bytes>"),
        ([decimal.Decimal("1"), dt.date(2026, 1, 1)], [1, "2026-01-01"]),
        ({"k": decimal.Decimal("2.5")}, {"k": 2.5}),
    ],
)
def test_to_jsonable(value, expected):
    assert to_jsonable(value) == expected
