"""/health/pipeline in database mode: the run log, the counts over it,
each mart's build and the row count of every table the API reads, all
from the test database, and nothing that locates it."""
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.schemas.pipeline import PipelineHealthOut
from app.services import response_cache, summaries
from tests.integration import grocery_db

MARTS = ["dashboard_summary", "store_summary", "department_summary", "exception_list",
         "dim_store"]


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


def _body(client: TestClient, path: str = "/health/pipeline") -> dict:
    resp = client.get(path)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    PipelineHealthOut.model_validate(body)
    return body


def _count(engine, table: str) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())


def test_the_database_answer_lists_the_run_marts_and_tables(client, use_database):
    body = _body(client)
    assert (body["source"], body["reason"]) == ("database", None)
    assert body["data_through"] == "2025-12-31"
    assert body["chain_id"] == grocery_db.FIXTURE_CHAIN

    [run] = body["runs"]
    assert run["status"] == "succeeded"
    assert (run["business_date_from"], run["business_date_to"]) == ("2024-01-01", "2025-12-31")
    assert run["started_at"].endswith("Z")
    assert run["rows_store"] is None  # the test load records no counts

    totals = body["run_totals"]
    counts = (totals["runs"], totals["succeeded"], totals["failed"], totals["running"])
    assert counts == (1, 1, 0, 0)
    assert totals["failed_since_last_success"] == 0
    assert totals["last_succeeded_at"].endswith("Z")

    marts = {m["name"]: m for m in body["marts"]}
    assert list(marts) == MARTS
    for name in grocery_db.SERVING_MARTS:
        assert marts[name]["readable"] and marts[name]["current"]
        assert marts[name]["source_load_id"] == run["run_id"]
        assert marts[name]["built_at"].endswith("Z")
    assert (marts["dim_store"]["source_load_id"], marts["dim_store"]["built_at"]) == (None, None)

    tables = {t["table"]: t for t in body["tables"]}
    assert tables["grocery.store_daily_metrics"]["layer"] == "landing"
    assert tables["marts.exception_list"]["layer"] == "mart"
    for name, table in tables.items():
        assert table["rows"] == _count(use_database, name), name


def test_runs_are_newest_first_and_the_counts_follow_failures(
    client, use_database, restore_canonical
):
    with use_database.begin() as conn:
        grocery_db.record_run(conn, status="failed")
        grocery_db.record_run(conn, status="failed")
        newest = grocery_db.record_run(conn, status="running", finished=False)
    body = _body(client, "/health/pipeline?runs=2")
    assert [r["run_id"] for r in body["runs"]] == [newest, newest - 1]
    assert body["runs"][0]["finished_at"] is None
    assert body["runs"][0]["duration_seconds"] is None
    totals = body["run_totals"]
    counts = (totals["runs"], totals["succeeded"], totals["failed"], totals["running"])
    assert counts == (4, 1, 2, 1)
    assert totals["failed_since_last_success"] == 2


def test_a_mart_behind_the_latest_load_is_not_current(client, use_database, restore_canonical):
    with use_database.begin() as conn:
        newer = grocery_db.record_run(conn)
        conn.execute(
            text("UPDATE grocery.store_daily_metrics SET load_id = :id WHERE date = :d"),
            {"id": newer, "d": date(2025, 12, 31)},
        )
    marts = {m["name"]: m for m in _body(client)["marts"]}
    assert marts["store_summary"]["current"] is False
    assert marts["store_summary"]["source_load_id"] == newer - 1


def test_an_unreadable_mart_is_reported_without_failing(client, use_database, restore_canonical):
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE marts.exception_list RENAME TO exception_list_x"))
    try:
        body = _body(client)
    finally:
        with use_database.begin() as conn:
            conn.execute(text("ALTER TABLE marts.exception_list_x RENAME TO exception_list"))
    tables = {t["table"]: t["rows"] for t in body["tables"]}
    assert tables["marts.exception_list"] is None
    assert tables["grocery.anomaly_flags"] == _count(use_database, "grocery.anomaly_flags")
    marts = {m["name"]: m for m in body["marts"]}
    exceptions = marts["exception_list"]
    assert (exceptions["readable"], exceptions["current"]) == (False, False)


def test_on_target_follows_the_clock(client, use_database, monkeypatch):
    monkeypatch.setattr(summaries, "now", lambda: datetime(2026, 1, 1, 18, tzinfo=UTC))
    body = _body(client)
    assert (body["target_data_through"], body["on_target"]) == ("2025-12-31", True)
    response_cache.clear()
    monkeypatch.setattr(summaries, "now", lambda: datetime(2026, 1, 3, 18, tzinfo=UTC))
    body = _body(client)
    assert (body["target_data_through"], body["on_target"]) == ("2026-01-02", False)


def test_the_answer_never_carries_the_connection_details_or_the_run_detail(
    client, use_database, restore_canonical
):
    with use_database.begin() as conn:
        conn.execute(text("UPDATE ops.pipeline_runs SET detail = 'secret-detail-text'"))
    url = use_database.url
    body = client.get("/health/pipeline").text
    for part in (url.host, url.database, url.username, "secret-detail-text"):
        assert part not in body


def test_only_the_default_answer_is_cached(client, use_database, restore_canonical):
    _body(client)
    _body(client, "/health/pipeline?runs=5")
    keys = [k for k in response_cache._entries if k[0] == "pipeline_health"]
    assert len(keys) == 1
    with use_database.begin() as conn:
        conn.execute(text("UPDATE marts.mart_builds SET built_at = built_at - interval '1 day'"))
    # Within the minute the default answer is the cached one; the build
    # row's change shows once the entry expires.
    cached = {m["name"]: m["built_at"] for m in _body(client)["marts"]}
    fresh = {m["name"]: m["built_at"] for m in _body(client, "/health/pipeline?runs=5")["marts"]}
    assert cached != fresh


# The ETL's revision 0007, as its migration creates the two tables.
DBT_TABLES = [
    """CREATE TABLE ops.dbt_builds (
        build_id BIGSERIAL PRIMARY KEY,
        invocation_id UUID NOT NULL UNIQUE,
        load_id BIGINT REFERENCES ops.pipeline_runs (run_id),
        started_at TIMESTAMPTZ NOT NULL,
        finished_at TIMESTAMPTZ NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
        tests_pass INTEGER NOT NULL, tests_warn INTEGER NOT NULL, tests_fail INTEGER NOT NULL,
        tests_error INTEGER NOT NULL, tests_skipped INTEGER NOT NULL,
        models_ok INTEGER NOT NULL, models_error INTEGER NOT NULL,
        models_skipped INTEGER NOT NULL,
        dbt_version TEXT NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE ops.dbt_test_results (
        build_id BIGINT NOT NULL REFERENCES ops.dbt_builds (build_id) ON DELETE CASCADE,
        test_id TEXT NOT NULL,
        test_name TEXT NOT NULL,
        model TEXT,
        status TEXT NOT NULL CHECK (status IN ('pass', 'warn', 'fail', 'error', 'skipped')),
        failures INTEGER,
        seconds DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (build_id, test_id))""",
]


@pytest.fixture
def dbt_tables(use_database) -> Iterator[None]:
    with use_database.begin() as conn:
        for statement in DBT_TABLES:
            conn.execute(text(statement))
    yield
    with use_database.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ops.dbt_test_results, ops.dbt_builds"))


def _record_build(engine, status: str, tests: list[tuple[str, str | None, str, int | None]]) -> int:
    statuses = ("pass", "warn", "fail", "error", "skipped")
    counts = {s: sum(1 for t in tests if t[2] == s) for s in statuses}
    with engine.begin() as conn:
        build_id = conn.execute(
            text(
                "INSERT INTO ops.dbt_builds (invocation_id, load_id, started_at, finished_at, "
                "status, "
                "tests_pass, tests_warn, tests_fail, tests_error, tests_skipped, models_ok, "
                "models_error, models_skipped, dbt_version) VALUES (gen_random_uuid(), "
                "(SELECT max(run_id) FROM ops.pipeline_runs), now() - interval '1 minute', now(), "
                ":status, :p, :w, :f, :e, :s, 14, 0, 0, '1.12.7') RETURNING build_id"
            ),
            {
                "status": status,
                "p": counts["pass"],
                "w": counts["warn"],
                "f": counts["fail"],
                "e": counts["error"],
                "s": counts["skipped"],
            },
        ).scalar_one()
        for i, (name, model, test_status, failures) in enumerate(tests):
            conn.execute(
                text("INSERT INTO ops.dbt_test_results VALUES (:b, :id, :n, :m, :s, :f, 0.05)"),
                {
                    "b": build_id,
                    "id": f"{name}.{i}",
                    "n": name,
                    "m": model,
                    "s": test_status,
                    "f": failures,
                },
            )
    return int(build_id)


def test_dbt_results_are_null_before_the_etl_records_builds(client, use_database):
    body = _body(client)
    assert (body["dbt_builds"], body["dbt_problems"]) == (None, None)


def test_no_recorded_build_is_an_empty_list(client, use_database, dbt_tables):
    body = _body(client)
    assert (body["dbt_builds"], body["dbt_problems"]) == ([], [])


def test_the_newest_builds_and_the_problems_of_the_newest(
    client, use_database, dbt_tables, restore_canonical
):
    _record_build(use_database, "failed", [("old_failure", None, "fail", 3)])
    newest = _record_build(
        use_database,
        "failed",
        [
            ("not_null_store_day_date", "store_day", "pass", 0),
            ("assert_store_sales_match_canonical_totals", None, "fail", 1),
            ("accepted_values_x", "dashboard_summary", "skipped", None),
            ("at_least_y", "store_day", "warn", 2),
            ("broken_sql_test", "store_day", "error", None),
        ],
    )
    body = _body(client)
    builds = body["dbt_builds"]
    assert [b["build_id"] for b in builds] == [newest, newest - 1]
    first = builds[0]
    assert (
        first["status"],
        first["tests_pass"],
        first["tests_fail"],
        first["tests_warn"],
        first["tests_error"],
        first["tests_skipped"],
    ) == ("failed", 1, 1, 1, 1, 1)
    assert first["finished_at"].endswith("Z") and first["load_id"] is not None
    assert body["dbt_problems"] == [
        {"test_name": "broken_sql_test", "model": "store_day", "status": "error", "failures": None},
        {
            "test_name": "assert_store_sales_match_canonical_totals",
            "model": None,
            "status": "fail",
            "failures": 1,
        },
        {"test_name": "at_least_y", "model": "store_day", "status": "warn", "failures": 2},
    ]


def test_a_build_that_passed_has_no_problems(client, use_database, dbt_tables):
    _record_build(use_database, "succeeded", [("not_null_a", "store_day", "pass", 0)])
    body = _body(client)
    assert body["dbt_builds"][0]["status"] == "succeeded"
    assert body["dbt_problems"] == []


def test_at_most_ten_builds_are_listed(client, use_database, dbt_tables):
    for _ in range(12):
        _record_build(use_database, "succeeded", [])
    assert len(_body(client)["dbt_builds"]) == 10
