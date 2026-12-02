"""DATABASE_URL: one connection string for the grocery and macro data.

Hosting platforms hand out URLs in several spellings. All of them must
end up on the psycopg2 driver with the query string (sslmode) intact,
and the URL must never appear in a repr, a log line or a response.
"""
import pytest

from app.core.config import Settings, normalise_database_url


@pytest.mark.parametrize(
    "raw",
    [
        "postgresql://reader:pw@db.example:5432/econ?sslmode=require",
        "postgres://reader:pw@db.example:5432/econ?sslmode=require",
        "postgresql+psycopg2://reader:pw@db.example:5432/econ?sslmode=require",
    ],
)
def test_accepted_spellings_normalise_to_psycopg2_and_keep_sslmode(raw):
    url = normalise_database_url(raw)
    assert url.drivername == "postgresql+psycopg2"
    assert url.host == "db.example"
    assert url.database == "econ"
    assert url.query["sslmode"] == "require"


@pytest.mark.parametrize("raw", ["mysql://u@h/db", "sqlite:///x.db", "postgresql+asyncpg://u@h/db"])
def test_other_schemes_are_refused(raw):
    with pytest.raises(ValueError, match="DATABASE_URL"):
        normalise_database_url(raw)


def test_refusal_message_does_not_echo_the_url():
    with pytest.raises(ValueError) as info:
        normalise_database_url("mysql://user:secret@private-host/db")
    assert "secret" not in str(info.value)
    assert "private-host" not in str(info.value)


def test_database_url_wins_over_db_fields():
    built = Settings(
        _env_file=None,
        DATABASE_URL="postgres://reader:pw@pooled.example/econ?sslmode=require",
        DB_HOST="other",
        DB_NAME="other",
        DB_USER="other",
    )
    assert built.database_configured is True
    assert built.grocery_database_configured is True
    assert built.database_url.host == "pooled.example"


def test_db_fields_alone_configure_the_macro_side_but_not_grocery_database_mode():
    built = Settings(_env_file=None, DB_HOST="db", DB_NAME="econ", DB_USER="reader")
    assert built.database_configured is True
    assert built.grocery_database_configured is False


def test_url_is_hidden_in_the_settings_repr():
    built = Settings(_env_file=None, DATABASE_URL="postgresql://reader:hunter2@secret-host/econ")
    assert "hunter2" not in repr(built)
    assert "secret-host" not in repr(built)


def test_pool_defaults_suit_a_pooled_serverless_database():
    built = Settings(_env_file=None)
    assert built.DB_POOL_SIZE <= 3
    assert built.DB_MAX_OVERFLOW <= 2
    assert 0 < built.DB_CONNECT_TIMEOUT <= 10
    assert 0 < built.DB_POOL_RECYCLE_SECONDS <= 600
