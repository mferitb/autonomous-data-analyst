from datetime import datetime

from langchain_core.tools import tool


@tool
def get_current_system_date(query: str = "") -> str:
    """
    Returns the current date and time of the system.
    The agent MUST use this tool whenever the user asks a time-relative question
    such as 'today', 'this month', 'last year', or 'recently'.
    """
    current_date = datetime.now().strftime("%Y-%m-%d")
    return f"The current system date is: {current_date}"
