"""Fixtures for the tests that run against a real PostgreSQL server.

Set TEST_DATABASE_URL to a SQLAlchemy URL for a disposable database, for
example ``postgresql+psycopg2://postgres:postgres@localhost:5432/economic_test``.
Without it every test in this directory is skipped, so a plain ``pytest``
needs no database.

The tests create the schemas and tables from app/models/economic.py,
truncate them before each test and drop the tables at the end of the
session. The database name must end in "_test" or start with "test_" so
that a URL copied from a real deployment is refused rather than wiped.
"""
import os
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import session as session_module
from app.db.session import Base
from app.main import app
from app.models.economic import (
    DimSeries,
    FactObservation,
    MartEconomicSummary,
    MartGdp,
    MartInflation,
    MartLaborMarket,
)
from app.services import grocery_source
from tests.integration import grocery_db

SCHEMAS = ("raw", "public_analytics")

# Inserted out of alphabetical order so a query without ORDER BY would
# return them in insertion order rather than series_id order.
SERIES = [
    ("UNRATE", "Unemployment Rate", "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "BLS"),
    ("GDP", "Gross Domestic Product", "FRED"),
    ("PAYEMS", "All Employees, Total Nonfarm", "BLS"),
    ("AHETPI", "Average Hourly Earnings", None),
]

# raw.fact_economic_observations stores the date as text. The last row is
# malformed on purpose: the service skips values that are not ISO dates.
OBSERVATIONS = [
    ("CPIAUCSL", "Consumer Price Index", "2024-03-01", 312.0, "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "2024-01-01", 310.0, "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "2024-02-01", 311.0, "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "2024-04-01", 313.0, "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "not-a-date", 999.0, "BLS"),
    ("UNRATE", "Unemployment Rate", "2024-01-01", 3.7, "BLS"),
    ("UNRATE", "Unemployment Rate", "2024-02-01", None, "BLS"),
]

MART_ROWS = {
    MartInflation: [
        ("CPIAUCSL", date(2024, 2, 1), "Consumer Price Index", 311.0, "BLS"),
        ("CPIAUCSL", date(2024, 1, 1), "Consumer Price Index", 310.0, "BLS"),
        ("CPIAUCSL", date(2024, 3, 1), "Consumer Price Index", 312.0, "BLS"),
        ("PCEPI", date(2024, 1, 1), "PCE Price Index", 120.5, "BEA"),
    ],
    MartLaborMarket: [
        ("UNRATE", date(2024, 2, 1), "Unemployment Rate", 3.9, "BLS"),
        ("UNRATE", date(2024, 1, 1), "Unemployment Rate", 3.7, "BLS"),
        ("PAYEMS", date(2024, 1, 1), "All Employees, Total Nonfarm", 157000.0, "BLS"),
    ],
    MartGdp: [
        ("GDP", date(2023, 10, 1), "Gross Domestic Product", 27940.0, "FRED"),
        ("GDP", date(2024, 1, 1), "Gross Domestic Product", 28270.0, "FRED"),
    ],
}

SUMMARY_ROWS = [
    ("UNRATE", "Unemployment Rate", "BLS", date(2024, 2, 1), 3.9),
    ("CPIAUCSL", "Consumer Price Index", "BLS", date(2024, 3, 1), 312.0),
    ("GDP", "Gross Domestic Product", "FRED", date(2024, 1, 1), 28270.0),
]


def is_disposable_database_name(name: str) -> bool:
    """True for names that mark a throwaway database: ``x_test`` or ``test_x``."""
    return name.endswith("_test") or name.startswith("test_")


def _test_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set; PostgreSQL integration tests need a database")
    database = make_url(url).database or ""
    if not is_disposable_database_name(database):
        pytest.skip(
            f"database name {database!r} does not end in '_test' or start with 'test_'; "
            "refusing to wipe it"
        )
    return url


@pytest.fixture(scope="session")
def pg_engine() -> Iterator[Engine]:
    """Engine for the disposable test database, with the schema in place."""
    engine = create_engine(_test_url())
    with engine.begin() as conn:
        for schema in SCHEMAS:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def empty_db(pg_engine: Engine) -> Engine:
    """The schema with every table empty."""
    tables = ", ".join(f"{t.schema}.{t.name}" for t in Base.metadata.sorted_tables)
    with pg_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables}"))
    return pg_engine


@pytest.fixture
def seeded_db(empty_db: Engine) -> Engine:
    """The schema with a few rows in every table the macro routes read."""
    with Session(empty_db) as db:
        db.add_all(DimSeries(series_id=s, series_name=n, source=src) for s, n, src in SERIES)
        db.add_all(
            FactObservation(series_id=s, series_name=n, date=d, value=v, source=src)
            for s, n, d, v, src in OBSERVATIONS
        )
        for model, rows in MART_ROWS.items():
            db.add_all(
                model(series_id=s, observation_date=d, series_name=n, value=v, source=src)
                for s, d, n, v, src in rows
            )
        db.add_all(
            MartEconomicSummary(
                series_id=s, series_name=n, source=src, latest_date=d, latest_value=v
            )
            for s, n, src, d, v in SUMMARY_ROWS
        )
        db.commit()
    return empty_db


@pytest.fixture
def pg_session(seeded_db: Engine) -> Iterator[Session]:
    with Session(seeded_db) as db:
        yield db


def _client_for(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A client with no dependency overrides: get_db builds its engine
    from the DB_* settings, which are pointed at the test database."""
    url = engine.url
    for name, value in {
        "DB_HOST": url.host,
        "DB_PORT": url.port or 5432,
        "DB_NAME": url.database,
        "DB_USER": url.username,
        "DB_PASSWORD": url.password,
    }.items():
        monkeypatch.setattr(settings, name, value)
    session_module.get_engine.cache_clear()
    session_module.get_sessionmaker.cache_clear()
    app.dependency_overrides.clear()
    try:
        with TestClient(app) as client:
            yield client
    finally:
        if session_module.get_engine.cache_info().currsize:
            session_module.get_engine().dispose()
        session_module.get_engine.cache_clear()
        session_module.get_sessionmaker.cache_clear()


@pytest.fixture
def pg_client(seeded_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    yield from _client_for(seeded_db, monkeypatch)


@pytest.fixture
def empty_pg_client(empty_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    yield from _client_for(empty_db, monkeypatch)


# ---------------------------------------------------------------------------
# Grocery landing tables
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def grocery_engine() -> Iterator[Engine]:
    """The disposable database with the landing tables holding the
    bundled files (one run). Tests that change the data restore it."""
    engine = create_engine(_test_url())
    grocery_db.create_schema(engine)
    grocery_db.load_canonical(engine)
    yield engine
    grocery_db.drop_schema(engine)
    engine.dispose()


def _reset_grocery_state() -> None:
    session_module.get_engine.cache_clear()
    session_module.get_sessionmaker.cache_clear()
    grocery_source.reset()


@pytest.fixture
def use_database(grocery_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Point DATABASE_URL at the test database for one test."""
    url = grocery_engine.url.render_as_string(hide_password=False)
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(url))
    _reset_grocery_state()
    yield grocery_engine
    if session_module.get_engine.cache_info().currsize:
        session_module.get_engine().dispose()
    _reset_grocery_state()


@pytest.fixture
def restore_canonical(grocery_engine: Engine) -> Iterator[Engine]:
    """For tests that change the landing tables: reload the bundled
    files afterwards."""
    yield grocery_engine
    grocery_db.load_canonical(grocery_engine)
