"""/health in database mode: every data set from the landing tables, the
latest run, staleness, and nothing that locates the database."""
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import summaries


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c


def test_health_reports_the_database_source_and_the_last_run(client, use_database):
    resp = client.get("/health")
    assert resp.status_code == 200
    grocery = resp.json()["grocery_pipeline"]
    assert (grocery["status"], grocery["mode"], grocery["reason"]) == (
        "healthy", "database", None,
    )
    assert grocery["data_through"] == "2025-12-31"
    assert grocery["last_run"]["status"] == "succeeded"
    assert grocery["last_run"]["finished_at"] is not None
    datasets = grocery["datasets"]
    for name in ("store_daily_metrics", "department_daily_metrics", "anomaly_flags"):
        assert datasets[name] == {
            "source": "database", "readable": True, "data_through": "2025-12-31",
        }
    assert datasets["dim_stores"]["source"] == "database"
    assert datasets["detection_quality"]["source"] == "fixture"


def test_health_is_stale_when_the_data_is_old(client, use_database, monkeypatch):
    monkeypatch.setattr(summaries, "now", lambda: datetime(2026, 12, 2, 18, tzinfo=UTC))
    assert client.get("/health").json()["grocery_pipeline"]["stale"] is True
    monkeypatch.setattr(summaries, "now", lambda: datetime(2026, 1, 2, 18, tzinfo=UTC))
    assert client.get("/health").json()["grocery_pipeline"]["stale"] is False


def test_health_and_freshness_never_carry_the_connection_details(client, use_database):
    url = use_database.url
    for path in ("/health", "/freshness", "/summary/stores"):
        text = client.get(path).text
        assert url.host not in text
        assert url.database not in text
        assert url.username not in text


def test_run_times_are_utc_whatever_the_session_time_zone(client, use_database, monkeypatch):
    """libpq sets the session time zone from PGTZ; the API must still
    return UTC, as the contract says."""
    from app.db import session as session_module
    from app.services import grocery_source

    monkeypatch.setenv("PGTZ", "America/Chicago")
    session_module.get_engine().dispose()
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    run = client.get("/freshness").json()["last_run"]
    assert run["started_at"].endswith(("+00:00", "Z"))
    assert run["finished_at"].endswith(("+00:00", "Z"))
