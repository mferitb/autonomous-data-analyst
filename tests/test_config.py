import pytest
from sqlalchemy.engine import make_url

from app.config import Settings


@pytest.mark.parametrize(
    "password",
    ["simple", "it's p@ss:w/rd", "with space", "plus+sign", "percent%20literal", "#?&=[]"],
)
def test_database_urls_keep_credentials_exactly(password):
    settings = Settings(
        _env_file=None,
        POSTGRES_USER="admin user",
        POSTGRES_PASSWORD=password,
        ANALYST_DB_USER="analyst",
        ANALYST_DB_PASSWORD=password,
        POSTGRES_HOST="db",
        POSTGRES_PORT=5433,
        POSTGRES_DB="analytics_db",
    )

    for url, username in [(settings.database_url, "admin user"), (settings.analyst_database_url, "analyst")]:
        parsed = make_url(url)
        assert parsed.drivername == "postgresql+psycopg2"
        assert parsed.username == username
        assert parsed.password == password
        assert (parsed.host, parsed.port, parsed.database) == ("db", 5433, "analytics_db")
