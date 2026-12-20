"""Database mode against a real Postgres: when it is on, when it falls
back to the bundled files, and data the files do not have.
"""
from collections.abc import Iterator
from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from app.main import app
from app.services import grocery_source
from app.services.grocery_repository import DatabaseRepository, RowFilter
from tests.integration import grocery_db

NEW_DAY = date(2026, 1, 1)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c


def _add_day(engine, day: date) -> int:
    """Copy 2025-12-31 to ``day`` with sales doubled, as a new run."""
    last = date(2025, 12, 31)
    with engine.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=day, date_to=day)
        for name in grocery_db.DAILY_TABLES:
            df = pd.read_parquet(grocery_db.FIXTURES / f"{name}.parquet")
            df = df[df["date"] == last].copy()
            df["date"] = day
            if name == "store_daily_metrics":
                df["total_sales"] = df["total_sales"] * 2
            grocery_db.insert_daily(conn, name, df, run_id)
    return run_id


def test_empty_landing_tables_serve_only_what_the_files_hold(
    client, use_database, restore_canonical
):
    grocery_db.truncate(use_database)
    state = grocery_source.resolve_state()
    assert (state.source, state.reason) == ("fixture", "empty")
    resp = client.get("/store-metrics", params={"end_date": "2025-12-31", "limit": 1})
    assert (resp.json()["total"], resp.json()["served_from"]) == (16081, "fixture")
    later = client.get("/store-metrics", params={"limit": 1})
    assert later.status_code == 503
    assert later.json()["reason"] == "empty"


def test_missing_landing_tables_serve_fixtures(client, use_database, restore_canonical):
    with use_database.begin() as conn:
        conn.execute(
            text("ALTER TABLE grocery.store_daily_metrics RENAME TO store_daily_metrics_x")
        )
    try:
        state = grocery_source.resolve_state()
    finally:
        with use_database.begin() as conn:
            conn.execute(
                text("ALTER TABLE grocery.store_daily_metrics_x RENAME TO store_daily_metrics")
            )
    assert (state.source, state.reason) == ("fixture", "empty")


def test_no_pipeline_run_yet_still_serves_the_database(use_database, restore_canonical):
    with use_database.begin() as conn:
        conn.execute(text("DELETE FROM ops.pipeline_runs"))
    state = grocery_source.resolve_state()
    assert state.source == "database"
    assert state.last_run is None


def test_a_missing_run_log_still_serves_the_database(use_database):
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE ops.pipeline_runs RENAME TO pipeline_runs_x"))
    try:
        state = grocery_source.resolve_state()
    finally:
        with use_database.begin() as conn:
            conn.execute(text("ALTER TABLE ops.pipeline_runs_x RENAME TO pipeline_runs"))
    assert (state.source, state.data_through, state.last_run) == (
        "database", date(2025, 12, 31), None,
    )
    assert state.token == ("database", date(2025, 12, 31), None)


def test_the_data_state_is_read_in_one_statement(use_database):
    """Every grocery request reads the state before the response cache,
    so a cache hit costs this one round trip and no more."""
    from sqlalchemy import event

    from app.db.session import get_engine

    engine = get_engine()
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        state = grocery_source.resolve_state()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(statements) == 1, statements
    run = state.last_run
    assert run is not None and run.status == "succeeded"
    assert state.token == (
        "database", date(2025, 12, 31), (run.run_id, run.status, run.finished_at),
    )


def test_data_after_2025_is_served_in_database_mode(client, use_database, restore_canonical):
    run_id = _add_day(use_database, NEW_DAY)
    state = grocery_source.resolve_state()
    assert state.data_through == NEW_DAY
    assert state.last_run is not None and state.last_run.run_id == run_id

    page = client.get("/store-metrics", params={"start_date": "2026-01-01"}).json()
    # A copy of 2025-12-31, when the 24 stores open by then traded.
    assert page["total"] == 24
    assert [row["store_id"] for row in page["items"]] == list(range(1, 25))
    assert all(row["date"] == "2026-01-01" for row in page["items"])

    whole = client.get(
        "/dashboard-summary", params={"start_date": "2025-12-31", "end_date": "2026-01-01"}
    ).json()
    first, second = whole["daily_sales_trend"]
    assert second["total_sales"] == pytest.approx(2 * first["total_sales"], abs=0.02)

    depts = client.get("/department-metrics", params={"start_date": "2026-01-01"}).json()
    canonical_last_day = client.get(
        "/department-metrics", params={"start_date": "2025-12-31", "end_date": "2025-12-31"}
    ).json()
    assert depts["total"] == canonical_last_day["total"]


def test_reloading_a_date_replaces_its_rows(use_database, restore_canonical):
    _add_day(use_database, NEW_DAY)
    _add_day(use_database, NEW_DAY)
    repo = DatabaseRepository(use_database)
    total, _rows = repo.store_rows(RowFilter(start_date=NEW_DAY), 200, 0)
    assert total == 24


def test_a_page_and_its_total_come_from_one_snapshot(use_database, restore_canonical):
    """A load that commits between the count and the page query must not
    show in one and not the other: total is the number of rows the same
    request can page through."""
    _add_day(use_database, NEW_DAY)
    repo = DatabaseRepository(use_database)
    later = date(2026, 1, 2)
    added = []

    def load_after_the_count(conn, cursor, statement, parameters, context, executemany):
        if "count(" in statement.lower() and not added:
            added.append(later)
            _add_day(use_database, later)

    event.listen(use_database, "after_cursor_execute", load_after_the_count)
    try:
        total, rows = repo.store_rows(RowFilter(start_date=NEW_DAY), 200, 0)
    finally:
        event.remove(use_database, "after_cursor_execute", load_after_the_count)

    assert added, "the second load ran between the two statements"
    assert total == len(rows) == 24
    assert {row["date"] for row in rows} == {NEW_DAY}
    # The next request sees the load that committed meanwhile.
    total, rows = repo.store_rows(RowFilter(start_date=NEW_DAY), 200, 0)
    assert total == len(rows) == 48


def test_a_failure_mid_request_answers_from_the_files_what_they_hold(client, use_database):
    boom = OperationalError("SELECT 1", {}, Exception("server closed the connection"))
    with patch.object(DatabaseRepository, "store_rows", side_effect=boom):
        resp = client.get("/store-metrics", params={"end_date": "2025-12-31", "limit": 3})
    assert resp.status_code == 200
    assert (resp.json()["total"], resp.json()["served_from"]) == (16081, "fixture")
    # The failure is remembered: the next request does not try the database.
    assert grocery_source.resolve_state().reason == "unreachable"


def test_a_failure_mid_request_past_the_files_is_503(client, use_database):
    boom = OperationalError("SELECT 1", {}, Exception("server closed the connection"))
    with patch.object(DatabaseRepository, "store_rows", side_effect=boom):
        resp = client.get("/store-metrics", params={"start_date": "2026-01-01"})
    assert resp.status_code == 503
    assert resp.json()["reason"] == "unreachable"
    assert resp.json()["data_through"] == "2025-12-31"

