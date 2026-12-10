from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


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

    # Access control for /analyze.
    # API_KEYS: comma-separated keys accepted in the X-API-Key header. Empty = no
    # authentication (fine on your own machine, never on a shared network).
    API_KEYS: str = ""
    # Requests per client (API key, or IP address without keys) per minute; 0 = unlimited
    RATE_LIMIT_PER_MINUTE: int = 10
    # Questions processed at the same time; more are refused with 429 (the local LLM
    # handles one at a time well, a queue of slow requests helps nobody)
    MAX_CONCURRENT_ANALYSES: int = 2

    @property
    def api_keys(self) -> list[str]:
        return [key.strip() for key in self.API_KEYS.split(",") if key.strip()]

    def _url(self, username: str, password: str) -> str:
        # Let SQLAlchemy escape the credentials: hand-made quoting (e.g. quote_plus)
        # turns spaces into "+", which SQLAlchemy does not decode back.
        return URL.create(
            "postgresql+psycopg2",
            username=username,
            password=password,
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DB,
        ).render_as_string(hide_password=False)

    @property
    def database_url(self) -> str:
        return self._url(self.POSTGRES_USER, self.POSTGRES_PASSWORD)

    @property
    def analyst_database_url(self) -> str:
        return self._url(self.ANALYST_DB_USER, self.ANALYST_DB_PASSWORD)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
