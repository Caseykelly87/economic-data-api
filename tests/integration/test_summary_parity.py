"""The page summaries are identical from the database and from the files,
with and without the dbt department mart, and the response cache follows
the pipeline run log.
"""
from collections.abc import Iterator
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import settings
from app.main import app
from app.services import grocery_source, response_cache
from tests.integration import grocery_db

PATHS = [
    "/summary/dashboard",
    "/summary/stores",
    "/summary/stores/1",
    "/summary/stores/6",
    "/summary/departments",
    "/summary/departments/1",
    "/summary/departments/10",
    "/summary/exceptions",
    "/summary/exceptions?start_date=2025-06-01&end_date=2025-06-30",
    "/summary/exceptions?limit=25&offset=50",
    "/summary/exceptions?limit=7&offset=470",
    "/summary/exceptions?start_date=2025-01-01&end_date=2025-06-30&limit=10&offset=5",
    "/summary/exceptions?offset=1000",
    "/dashboard-summary?start_date=2024-01-01&end_date=2025-12-31",
]

# What the ETL's dbt project builds as marts.department_summary, written
# out in SQL for the test: exact duplicates dropped, one whole-window row
# and one row per calendar month for each department.
MART_SQL = """
CREATE SCHEMA IF NOT EXISTS marts;
DROP TABLE IF EXISTS marts.department_summary;
CREATE TABLE marts.department_summary AS
WITH all_rows AS (
    SELECT date, store_id, department_id, net_sales, transactions, units_sold,
           gross_margin_pct
    FROM grocery.department_daily_metrics
), unique_rows AS (
    SELECT DISTINCT * FROM all_rows
), periods AS (
    SELECT 'window'::text AS period_grain, NULL::date AS month, * FROM unique_rows
    UNION ALL
    SELECT 'month', date_trunc('month', date)::date, * FROM unique_rows
), dropped AS (
    SELECT 'window'::text AS period_grain, NULL::date AS month, department_id,
           count(*) - count(DISTINCT (date, store_id, department_id, net_sales, transactions,
                                      units_sold, gross_margin_pct)) AS n
    FROM all_rows GROUP BY department_id
), sums AS (
    SELECT period_grain, month, department_id,
           min(date) AS period_start, max(date) AS period_end,
           sum(net_sales) AS net_sales, sum(transactions)::bigint AS transactions,
           sum(units_sold)::bigint AS units_sold, count(DISTINCT store_id)::int AS store_count,
           count(DISTINCT date)::int AS days_with_sales,
           sum(net_sales * gross_margin_pct) AS gross_margin_dollars
    FROM periods GROUP BY period_grain, month, department_id
)
SELECT s.period_grain, s.month AS period_month, s.period_start, s.period_end,
       s.department_id, s.net_sales,
       s.transactions, s.units_sold, s.store_count, s.days_with_sales,
       s.gross_margin_dollars, s.gross_margin_dollars / NULLIF(s.net_sales, 0) AS gross_margin_pct,
       s.net_sales / sum(s.net_sales) OVER (PARTITION BY s.period_grain, s.month)
           AS revenue_share,
       coalesce(d.n, 0)::int AS exact_duplicate_rows_dropped
FROM sums s
LEFT JOIN dropped d
  ON d.period_grain = s.period_grain AND d.department_id = s.department_id;
"""


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


@pytest.fixture
def department_mart(grocery_engine):
    with grocery_engine.begin() as conn:
        conn.execute(text(MART_SQL))
    yield grocery_engine
    with grocery_engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS marts.department_summary"))


def _without_freshness(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "freshness"}


def _from_files(client, monkeypatch, path) -> dict:
    with monkeypatch.context() as m:
        m.setattr(settings, "DATABASE_URL", None)
        grocery_source.reset()
        resp = client.get(path)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.parametrize("path", PATHS)
def test_summaries_are_identical_from_the_database(client, use_database, monkeypatch, path):
    from_db = client.get(path).json()
    from_files = _from_files(client, monkeypatch, path)
    if "freshness" in from_db:
        assert from_db["freshness"]["source"] == "database"
        assert from_files["freshness"]["source"] == "fixture"
    assert _without_freshness(from_db) == _without_freshness(from_files)


def test_departments_from_the_mart_match_the_files(
    client, use_database, department_mart, monkeypatch
):
    from app.services.grocery_repository import DatabaseRepository

    overview, dropped = DatabaseRepository(use_database)._current_department_mart() or (None, 0)
    assert overview is not None and dropped == 29
    from_db = client.get("/summary/departments").json()
    from_files = _from_files(client, monkeypatch, "/summary/departments")
    assert _without_freshness(from_db) == _without_freshness(from_files)


def test_a_mart_behind_the_landing_tables_is_not_used(
    use_database, department_mart, restore_canonical
):
    from app.services.grocery_repository import DatabaseRepository

    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn)
        df = pd.read_parquet(grocery_db.FIXTURES / "department_daily_metrics.parquet")
        df = df[df["date"] == date(2025, 12, 31)].copy()
        df["date"] = date(2026, 1, 1)
        grocery_db.insert_daily(conn, "department_daily_metrics", df, run_id)
    repo = DatabaseRepository(use_database)
    assert repo._current_department_mart() is None
    overview, _dropped = repo.department_overview()
    # The fallback includes the new day the mart does not have.
    assert overview["net_sales"].sum() > 0
    files = pd.read_parquet(grocery_db.FIXTURES / "department_daily_metrics.parquet")
    assert overview["net_sales"].sum() > files.drop_duplicates()["net_sales"].sum()


def test_a_new_run_invalidates_cached_summaries(client, use_database, restore_canonical):
    first = client.get("/summary/dashboard").json()
    again = client.get("/summary/dashboard").json()
    hits = response_cache.stats()["hits"]
    assert hits >= 1
    assert _without_freshness(again) == _without_freshness(first)

    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=date(2026, 1, 1), date_to=date(2026, 1, 1))
        df = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
        df = df[df["date"] == date(2025, 12, 31)].copy()
        df["date"] = date(2026, 1, 1)
        grocery_db.insert_daily(conn, "store_daily_metrics", df, run_id)

    after = client.get("/summary/dashboard").json()
    assert after["window"]["end"] == "2026-01-01"
    assert after["freshness"]["last_run"]["run_id"] == run_id
    assert after["totals"]["total_sales"] > first["totals"]["total_sales"]


def test_a_finished_run_invalidates_even_with_the_same_id(client, use_database, restore_canonical):
    """A run row goes from running to succeeded when the job ends; the
    cache must not keep what it built while the run was still writing."""
    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, status="running", finished=False)
    client.get("/summary/stores")
    with use_database.begin() as conn:
        conn.execute(
            text("UPDATE ops.pipeline_runs SET status = 'succeeded', finished_at = now() "
                 "WHERE run_id = :id"),
            {"id": run_id},
        )
    misses = response_cache.stats()["misses"]
    body = client.get("/summary/stores").json()
    assert response_cache.stats()["misses"] == misses + 1
    assert body["freshness"]["last_run"]["status"] == "succeeded"


GRANTLESS = "api_no_mart_grant_test"


def test_a_mart_without_a_grant_falls_back_for_that_aggregate_only(
    client, grocery_engine, department_mart, monkeypatch
):
    """dbt rebuilds the mart table, which drops its grants unless default
    privileges are set. The departments summary must then come from the
    landing tables, and nothing else may switch to the files."""
    from pydantic import SecretStr

    from app.db import session as session_module

    # The role logs in with the test database's own password: a server that
    # asks for one over TCP (the CI service container) refuses a role without.
    password = grocery_engine.url.password
    quoted = (password or "").replace("'", "''")
    password_clause = f" PASSWORD '{quoted}'" if password else ""
    with grocery_engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {GRANTLESS}"))
        conn.execute(text(f"CREATE ROLE {GRANTLESS} LOGIN{password_clause}"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA grocery, ops, marts TO {GRANTLESS}"))
        conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops TO {GRANTLESS}"))
    url = grocery_engine.url.set(username=GRANTLESS)
    monkeypatch.setattr(
        settings, "DATABASE_URL", SecretStr(url.render_as_string(hide_password=False))
    )
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    try:
        from_db = client.get("/summary/departments").json()
        stores = client.get("/summary/stores").json()
    finally:
        session_module.get_engine().dispose()
        session_module.get_engine.cache_clear()
        grocery_source.reset()
        with grocery_engine.begin() as conn:
            conn.execute(text(f"DROP OWNED BY {GRANTLESS}"))
            conn.execute(text(f"DROP ROLE {GRANTLESS}"))
    assert from_db["freshness"]["source"] == "database"
    assert stores["freshness"]["source"] == "database"
    from_files = _from_files(client, monkeypatch, "/summary/departments")
    assert _without_freshness(from_db) == _without_freshness(from_files)
