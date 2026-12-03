"""/health in database mode: every data set from the landing tables, the
latest run, staleness, and nothing that locates the database."""
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.services import summaries
from tests.integration import grocery_db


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
    assert run["started_at"].endswith("Z")
    assert run["finished_at"].endswith("Z")


def test_macro_last_refresh_is_null_while_every_run_skipped_it(client, use_database):
    macro = client.get("/health").json()["macro_pipeline"]
    assert macro == {"status": "healthy", "last_refresh": None}


def test_macro_last_refresh_is_the_latest_run_that_tried_a_refresh(
    client, use_database, restore_canonical
):
    """A failed refresh shows on /health even when later runs skipped
    the macro step, and a failure does not change the overall status."""
    with use_database.begin() as conn:
        grocery_db.record_run(conn, macro_status="succeeded")
        failed = grocery_db.record_run(conn, macro_status="failed")
        grocery_db.record_run(conn, macro_status="skipped")
        grocery_db.record_run(conn, macro_status=None, status="running", finished=False)
        finished_at = conn.execute(
            text("SELECT finished_at FROM ops.pipeline_runs WHERE run_id = :id"), {"id": failed}
        ).scalar_one()
    body = client.get("/health").json()
    assert body["status"] == "healthy"
    refresh = body["macro_pipeline"]["last_refresh"]
    assert (refresh["status"], refresh["run_id"]) == ("failed", failed)
    assert refresh["finished_at"].endswith("Z")
    assert datetime.fromisoformat(refresh["finished_at"]) == finished_at


def test_macro_last_refresh_is_null_without_a_run_log(client, use_database):
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE ops.pipeline_runs RENAME TO pipeline_runs_x"))
    try:
        body = client.get("/health").json()
    finally:
        with use_database.begin() as conn:
            conn.execute(text("ALTER TABLE ops.pipeline_runs_x RENAME TO pipeline_runs"))
    assert body["macro_pipeline"] == {"status": "healthy", "last_refresh": None}


MARTS = ["dashboard_summary", "store_summary", "department_summary", "exception_list",
         "store_day", "dim_store"]


def test_health_lists_each_mart_and_what_the_summaries_are_served_from(client, use_database):
    from app.schemas.health import HealthOut

    body = client.get("/health").json()
    HealthOut.model_validate(body)
    grocery = body["grocery_pipeline"]
    assert grocery["served_from"] == "mart"
    marts = grocery["marts"]
    assert list(marts) == MARTS
    for name in MARTS[:-1]:
        assert marts[name] == {"readable": True, "current": True, "data_through": "2025-12-31"}
    assert marts["dim_store"] == {"readable": True, "current": True, "data_through": None}


def test_health_names_a_missing_mart_and_the_landing_fallback(client, use_database):
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE marts.exception_list RENAME TO exception_list_x"))
    try:
        resp = client.get("/health")
    finally:
        with use_database.begin() as conn:
            conn.execute(text("ALTER TABLE marts.exception_list_x RENAME TO exception_list"))
    from app.schemas.health import HealthOut

    HealthOut.model_validate(resp.json())
    grocery = resp.json()["grocery_pipeline"]
    assert resp.status_code == 200
    assert grocery["status"] == "healthy"
    assert grocery["served_from"] == "landing"
    assert grocery["marts"]["exception_list"] == {
        "readable": False, "current": False, "data_through": None,
    }
    assert grocery["marts"]["dashboard_summary"]["current"] is True


def test_health_marks_marts_behind_the_latest_load(client, use_database, restore_canonical):
    import pandas as pd

    day = datetime(2024, 2, 12).date()
    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=day, date_to=day)
        df = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
        grocery_db.insert_daily(conn, "store_daily_metrics", df[df["date"] == day], run_id)
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["served_from"] == "landing"
    assert grocery["marts"]["store_summary"] == {
        "readable": True, "current": False, "data_through": "2025-12-31",
    }
