"""
The SQL tools the agent works with, and the ReAct agent that uses them.

These replace langchain-community's SQLDatabaseToolkit and create_sql_agent
(the package is sunset). Tool names, descriptions and the prompt layout are
kept the same, so the model sees what it saw before.
"""

from typing import Any, Callable, List, Sequence

from langchain_classic.agents import AgentExecutor, create_react_agent
from langchain_classic.agents.agent import RunnableAgent
from langchain_classic.agents.mrkl.prompt import FORMAT_INSTRUCTIONS
from langchain_core.language_models import BaseLanguageModel
from langchain_core.prompts import PromptTemplate
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.agent.results import QUERY_TOOL_NAME
from app.agent.sql_guard import ReadOnlySQLDatabase

LIST_TOOL_NAME = "sql_db_list_tables"
SCHEMA_TOOL_NAME = "sql_db_schema"
CHECKER_TOOL_NAME = "sql_db_query_checker"

QUERY_CHECKER_PROMPT = """
{query}
Double check the {dialect} query above for common mistakes, including:
- Using NOT IN with NULL values
- Using UNION when UNION ALL should have been used
- Using BETWEEN for exclusive ranges
- Data type mismatch in predicates
- Properly quoting identifiers
- Using the correct number of arguments for functions
- Casting to the correct data type
- Using the proper columns for joins

If there are any of the above mistakes, rewrite the query. If there are no mistakes, just reproduce the original query.

Output the final SQL query only.

SQL Query: """

REACT_SUFFIX = """Begin!

Question: {input}
Thought: I should look at the tables in the database to see what I can query.  Then I should query the schema of the most relevant tables.
{agent_scratchpad}"""


class _QueryInput(BaseModel):
    query: str = Field(..., description="A detailed and correct SQL query.")


class _TablesInput(BaseModel):
    table_names: str = Field(
        ...,
        description=(
            "A comma-separated list of the table names for which to return the schema. "
            "Example input: 'table1, table2, table3'"
        ),
    )


class _EmptyInput(BaseModel):
    tool_input: str = Field("", description="An empty string")


class _SQLTool(BaseTool):
    """A tool backed by a plain callable.

    Unlike StructuredTool, the prompt shows only "name - description" (no Python
    signature), which is what the ReAct prompt has always shown the model.
    """

    handler: Callable[..., str]

    def _run(self, *args: Any, run_manager: Any = None, **kwargs: Any) -> str:
        return self.handler(*args, **kwargs)


def make_sql_tools(db: ReadOnlySQLDatabase, llm: BaseLanguageModel) -> List[BaseTool]:
    """List tables, show schemas, check a query, run a query."""

    def list_tables(tool_input: str = "") -> str:
        return ", ".join(db.get_usable_table_names())

    def table_schema(table_names: str) -> str:
        try:
            return db.get_table_info([name.strip() for name in table_names.split(",") if name.strip()])
        except ValueError as e:
            return f"Error: {e}"

    def run_query(query: str) -> str:
        try:
            return db.run(query)
        except SQLAlchemyError as e:   # includes UnsafeQueryError from the guard
            return f"Error: {e}"

    def check_query(query: str) -> str:
        reply = llm.invoke(QUERY_CHECKER_PROMPT.format(query=query, dialect=db.dialect))
        return getattr(reply, "content", reply)

    return [
        _SQLTool(
            name=QUERY_TOOL_NAME,
            args_schema=_QueryInput,
            handler=run_query,
            description=(
                "Input to this tool is a detailed and correct SQL query, output is a "
                "result from the database. If the query is not correct, an error message "
                "will be returned. If an error is returned, rewrite the query, check the "
                "query, and try again. If you encounter an issue with Unknown column "
                f"'xxxx' in 'field list', use {SCHEMA_TOOL_NAME} "
                "to query the correct table fields."
            ),
        ),
        _SQLTool(
            name=SCHEMA_TOOL_NAME,
            args_schema=_TablesInput,
            handler=table_schema,
            description=(
                "Input to this tool is a comma-separated list of tables, output is the "
                "schema and sample rows for those tables. "
                f"Be sure that the tables actually exist by calling {LIST_TOOL_NAME} first! "
                "Example Input: table1, table2, table3"
            ),
        ),
        _SQLTool(
            name=LIST_TOOL_NAME,
            args_schema=_EmptyInput,
            handler=list_tables,
            description="Input is an empty string, output is a comma-separated list of tables in the database.",
        ),
        _SQLTool(
            name=CHECKER_TOOL_NAME,
            args_schema=_QueryInput,
            handler=check_query,
            description=(
                "Use this tool to double check if your query is correct before executing "
                f"it. Always use this tool before executing a query with {QUERY_TOOL_NAME}!"
            ),
        ),
    ]


def create_sql_react_agent(
    llm: BaseLanguageModel,
    db: ReadOnlySQLDatabase,
    *,
    prefix: str,
    extra_tools: Sequence[BaseTool] = (),
    **executor_kwargs: Any,
) -> AgentExecutor:
    """A zero-shot ReAct agent (Thought / Action / Observation) over the SQL tools."""
    tools = make_sql_tools(db, llm) + list(extra_tools)
    template = "\n\n".join([prefix, "{tools}", FORMAT_INSTRUCTIONS, REACT_SUFFIX])
    agent = RunnableAgent(
        runnable=create_react_agent(llm, tools, PromptTemplate.from_template(template)),
        input_keys_arg=["input"],
        return_keys_arg=["output"],
    )
    return AgentExecutor(name="SQL Agent Executor", agent=agent, tools=tools, **executor_kwargs)
