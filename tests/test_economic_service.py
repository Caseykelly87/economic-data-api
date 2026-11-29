"""Tests for app.services.economic against a real database.

The route tests patch the service; these run the actual SQLAlchemy
queries against an in-memory SQLite database. SQLite has no schemas, so
the ``raw`` and ``public_analytics`` schemas the models name are attached
as in-memory databases on each connection.
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.session import Base, get_db
from app.main import app
from app.models.economic import (
    DimSeries,
    FactObservation,
    MartEconomicSummary,
    MartGdp,
    MartInflation,
    MartLaborMarket,
)
from app.schemas.economic import GdpOut, InflationOut, UnemploymentOut
from app.services import economic as svc

# Inserted out of alphabetical order so a query without ORDER BY returns
# them in insertion order, not series_id order.
SERIES = [
    ("UNRATE", "Unemployment Rate", "BLS"),
    ("CPIAUCSL", "Consumer Price Index", "BLS"),
    ("GDP", "Gross Domestic Product", "FRED"),
    ("PAYEMS", "All Employees, Total Nonfarm", "BLS"),
    ("AHETPI", "Average Hourly Earnings", None),
]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _attach_schemas(dbapi_connection, _record):
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS raw")
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS public_analytics")

    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    session.add_all(DimSeries(series_id=s, series_name=n, source=src) for s, n, src in SERIES)
    session.add_all(
        FactObservation(series_id="CPIAUCSL", series_name="CPI", date=d, value=v, source="BLS")
        for d, v in [
            ("2024-03-01", 312.2),
            ("2024-01-01", 310.3),
            ("2024-02-01", 311.1),
            ("not-a-date", 999.0),
        ]
    )
    session.add_all(
        MartInflation(series_id=s, observation_date=d, series_name=n, value=v, source="BLS")
        for s, n, d, v in [
            ("CPIAUCSL", "CPI", date(2024, 1, 1), 310.3),
            ("CPIAUCSL", "CPI", date(2024, 2, 1), 311.1),
            ("CPIAUCSL", "CPI", date(2024, 3, 1), 312.2),
            ("CPILFESL", "Core CPI", date(2024, 1, 1), 315.0),
            ("CPILFESL", "Core CPI", date(2024, 2, 1), 316.0),
        ]
    )
    session.add_all(
        MartLaborMarket(series_id="UNRATE", observation_date=d, series_name="Unemployment",
                        value=v, source="BLS")
        for d, v in [(date(2024, 1, 1), 3.7), (date(2024, 2, 1), 3.9)]
    )
    session.add_all(
        MartGdp(series_id="GDP", observation_date=d, series_name="GDP", value=v, source="FRED")
        for d, v in [(date(2023, 10, 1), 27_956.0), (date(2024, 1, 1), 28_269.0)]
    )
    session.add_all(
        MartEconomicSummary(series_id=s, series_name=n, source="BLS",
                            latest_date=date(2024, 3, 1), latest_value=v)
        for s, n, v in [("UNRATE", "Unemployment", 3.9), ("CPIAUCSL", "CPI", 312.2)]
    )
    session.commit()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def db_client(db):
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# --- /series pagination ----------------------------------------------------

def test_get_all_series_orders_by_series_id(db):
    total, items = svc.get_all_series(db, limit=50, offset=0)
    assert total == len(SERIES)
    assert [s.series_id for s in items] == sorted(s for s, _, _ in SERIES)


def test_series_pages_do_not_overlap_and_cover_every_series(db_client):
    pages = [
        db_client.get("/series", params={"limit": 2, "offset": offset}).json()
        for offset in (0, 2, 4)
    ]
    ids = [item["series_id"] for page in pages for item in page["items"]]
    assert all(page["total"] == len(SERIES) for page in pages)
    assert len(ids) == len(set(ids)), "a series appeared on two pages"
    assert ids == sorted(s for s, _, _ in SERIES)


# --- /series/{id} ------------------------------------------------------------

def test_get_series_by_id_returns_none_for_unknown_series(db):
    assert svc.get_series_by_id(db, "NOPE") is None


def test_get_series_by_id_returns_observations_in_date_order(db):
    detail = svc.get_series_by_id(db, "CPIAUCSL")
    assert detail.series_name == "Consumer Price Index"
    assert [(o.observation_date, o.value) for o in detail.observations] == [
        (date(2024, 1, 1), 310.3),
        (date(2024, 2, 1), 311.1),
        (date(2024, 3, 1), 312.2),
    ]


def test_get_series_by_id_skips_unparseable_dates(db):
    detail = svc.get_series_by_id(db, "CPIAUCSL")
    assert 999.0 not in [o.value for o in detail.observations]


def test_get_series_by_id_date_bounds_are_inclusive(db):
    detail = svc.get_series_by_id(
        db, "CPIAUCSL", start_date=date(2024, 2, 1), end_date=date(2024, 3, 1)
    )
    assert [o.observation_date for o in detail.observations] == [
        date(2024, 2, 1), date(2024, 3, 1)
    ]


def test_get_series_by_id_known_series_without_observations(db):
    detail = svc.get_series_by_id(db, "GDP")
    assert detail is not None
    assert detail.observations == []


# --- /metrics/* marts --------------------------------------------------------

def test_inflation_groups_rows_per_series_with_latest_observation(db):
    result = svc.get_inflation_series(db)
    assert all(isinstance(r, InflationOut) for r in result)
    by_id = {r.series_id: r for r in result}
    assert set(by_id) == {"CPIAUCSL", "CPILFESL"}
    assert by_id["CPIAUCSL"].latest_date == date(2024, 3, 1)
    assert by_id["CPIAUCSL"].latest_value == 312.2
    assert len(by_id["CPIAUCSL"].observations) == 3
    assert by_id["CPILFESL"].latest_value == 316.0


def test_inflation_filters_by_series_id(db):
    result = svc.get_inflation_series(db, series_id="CPILFESL")
    assert [r.series_id for r in result] == ["CPILFESL"]


def test_inflation_date_filter_moves_latest_observation(db):
    result = svc.get_inflation_series(
        db, series_id="CPIAUCSL", start_date=date(2024, 1, 1), end_date=date(2024, 2, 1)
    )
    assert len(result) == 1
    assert result[0].latest_date == date(2024, 2, 1)
    assert result[0].latest_value == 311.1


def test_inflation_window_with_no_rows_returns_empty_list(db):
    assert svc.get_inflation_series(db, start_date=date(2030, 1, 1)) == []


def test_unemployment_reads_labor_market_mart(db):
    result = svc.get_unemployment_series(db)
    assert len(result) == 1 and isinstance(result[0], UnemploymentOut)
    assert result[0].series_id == "UNRATE"
    assert result[0].latest_value == 3.9


def test_gdp_reads_gdp_mart(db):
    result = svc.get_gdp_series(db)
    assert len(result) == 1 and isinstance(result[0], GdpOut)
    assert result[0].latest_date == date(2024, 1, 1)
    assert result[0].latest_value == 28_269.0


# --- /insights/summary ---------------------------------------------------------

def test_summary_returns_every_indicator_sorted_by_series_id(db):
    summary = svc.get_summary(db)
    assert [i.series_id for i in summary.indicators] == ["CPIAUCSL", "UNRATE"]
    assert summary.indicators[0].latest_value == 312.2


def test_metrics_route_serves_service_result_end_to_end(db_client):
    body = db_client.get("/metrics/inflation", params={"series_id": "CPIAUCSL"}).json()
    assert body[0]["latest_value"] == 312.2
    assert body[0]["observations"][0] == {"observation_date": "2024-01-01", "value": 310.3}
