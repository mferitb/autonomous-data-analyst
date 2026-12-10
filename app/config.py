from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    # Admin connection (schema setup / maintenance only, never used by the agent)
    POSTGRES_USER: str = "admin"
    POSTGRES_PASSWORD: str = "adminpassword"
    POSTGRES_DB: str = "analytics_db"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432

    # Read-only connection used by the AI agent
    ANALYST_DB_USER: str = "analyst_readonly"
    ANALYST_DB_PASSWORD: str = "analystpassword"
    SQL_STATEMENT_TIMEOUT_MS: int = 15000

    # Maximum rows returned in the API response (row_count is still the full total)
    MAX_RESULT_ROWS: int = 100

    # Local LLM (Ollama). The default URL reaches Ollama on the host from inside Docker;
    # use http://localhost:11434 when running the API directly on your machine.
    OLLAMA_MODEL: str = "llama3.1"
    OLLAMA_BASE_URL: str = "http://host.docker.internal:11434"
    OLLAMA_TIMEOUT_SECONDS: float = 120.0

    # Agent loop limits
    AGENT_MAX_ITERATIONS: int = 20
    AGENT_MAX_EXECUTION_TIME: float = 120.0
    # Print the agent's full Thought/Action trace (prompts and data) to stdout
    AGENT_VERBOSE: bool = False

    @property
    def database_url(self) -> str:
        return f"postgresql+psycopg2://{quote_plus(self.POSTGRES_USER)}:{quote_plus(self.POSTGRES_PASSWORD)}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def analyst_database_url(self) -> str:
        return f"postgresql+psycopg2://{quote_plus(self.ANALYST_DB_USER)}:{quote_plus(self.ANALYST_DB_PASSWORD)}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
