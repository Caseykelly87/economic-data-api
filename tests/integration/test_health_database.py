"""/health in database mode: every data set from the landing tables, the
latest run, staleness, and nothing that locates the database."""
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.schemas.health import HealthOut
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
         "dim_store"]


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


# --- run history and the freshness target -------------------------------

RUN_FIELDS = {
    "run_id", "status", "macro_status", "trigger", "chain_id", "started_at", "finished_at",
    "duration_seconds", "rows_store", "rows_department", "rows_flags",
}


# The run log's later columns, as the ETL's migrations add them.
RUN_COLUMNS = {
    "trigger": "ALTER TABLE ops.pipeline_runs ADD COLUMN trigger TEXT "
    "CONSTRAINT pipeline_runs_trigger_check CHECK (trigger ~ '^[a-z0-9_-]{1,32}$')",
    "chain_id": "ALTER TABLE ops.pipeline_runs ADD COLUMN chain_id TEXT "
    "CONSTRAINT pipeline_runs_chain_id_check CHECK (chain_id ~ '^[a-z0-9][a-z0-9-]{0,63}$')",
}


@pytest.fixture
def trigger_column(use_database, restore_canonical):
    """ops.pipeline_runs as the ETL's migration 0004 leaves it: the
    nullable, pattern-checked trigger column, and no chain_id yet."""
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE ops.pipeline_runs DROP COLUMN chain_id"))
    yield use_database
    with use_database.begin() as conn:
        conn.execute(text(RUN_COLUMNS["chain_id"]))


@pytest.fixture
def before_trigger_column(use_database, restore_canonical):
    """ops.pipeline_runs before the ETL's migration 0004."""
    with use_database.begin() as conn:
        conn.execute(
            text("ALTER TABLE ops.pipeline_runs DROP COLUMN trigger, DROP COLUMN chain_id")
        )
    yield use_database
    with use_database.begin() as conn:
        for ddl in RUN_COLUMNS.values():
            conn.execute(text(ddl))


def _add_run(conn, *, started, seconds, status="succeeded", trigger=None, with_trigger=False,
             rows=(10, 20, 3), macro="skipped"):
    values = {
        "started": started,
        "finished": None if seconds is None else started + timedelta(seconds=seconds),
        "status": status, "macro": macro,
        "rs": rows[0], "rd": rows[1], "rf": rows[2], "trigger": trigger,
    }
    columns = ("started_at, finished_at, status, macro_status, rows_store, rows_department, "
               "rows_flags")
    params = ":started, :finished, :status, :macro, :rs, :rd, :rf"
    if with_trigger:
        columns += ", trigger"
        params += ", :trigger"
    return conn.execute(
        text(f"INSERT INTO ops.pipeline_runs ({columns}) VALUES ({params}) RETURNING run_id"),
        values,
    ).scalar_one()


def test_recent_runs_without_the_trigger_column_give_a_null_trigger(
    client, before_trigger_column
):
    """The canonical load is one run; the database is not migrated to
    0004 yet, so it has no trigger column."""
    with before_trigger_column.begin() as conn:
        started = datetime(2026, 12, 3, 10, 7, 4, tzinfo=UTC)
        run_id = _add_run(conn, started=started, seconds=95.5, rows=(1, 2, 3))
    body = client.get("/health").json()
    HealthOut.model_validate(body)
    runs = body["grocery_pipeline"]["recent_runs"]
    assert [r["run_id"] for r in runs] == [run_id, run_id - 1]
    assert set(runs[0]) == RUN_FIELDS
    assert runs[0] == {
        "run_id": run_id, "status": "succeeded", "macro_status": "skipped", "trigger": None,
        "chain_id": None, "started_at": "2026-12-03T10:07:04Z",
        "finished_at": "2026-12-03T10:08:39.500000Z",
        "duration_seconds": 95.5, "rows_store": 1, "rows_department": 2, "rows_flags": 3,
    }
    assert body["status"] == "healthy"


def test_recent_runs_are_the_last_seven_newest_first_with_their_trigger(client, trigger_column):
    engine = trigger_column
    base = datetime(2026, 12, 1, 10, 7, tzinfo=UTC)
    triggers = [None, "github-schedule", "cloud-scheduler", "manual", None, "github-schedule",
                "cloud-scheduler", "compose-rehearsal", "cloud-scheduler"]
    with engine.begin() as conn:
        ids = [
            _add_run(conn, started=base + timedelta(hours=i), seconds=60, trigger=t,
                     with_trigger=True)
            for i, t in enumerate(triggers)
        ]
    body = client.get("/health").json()
    HealthOut.model_validate(body)
    runs = body["grocery_pipeline"]["recent_runs"]
    assert [r["run_id"] for r in runs] == list(reversed(ids))[:7]
    assert [r["trigger"] for r in runs] == list(reversed(triggers))[:7]
    assert all(set(r) == RUN_FIELDS for r in runs)


def test_a_run_that_has_not_finished_has_no_finish_time_or_duration(
    client, use_database, restore_canonical
):
    with use_database.begin() as conn:
        run_id = _add_run(
            conn, started=datetime(2026, 12, 3, 10, 7, tzinfo=UTC), seconds=None,
            status="running", macro=None, rows=(None, None, None),
        )
    run = client.get("/health").json()["grocery_pipeline"]["recent_runs"][0]
    assert run["run_id"] == run_id
    assert (run["status"], run["macro_status"], run["finished_at"], run["duration_seconds"]) == (
        "running", None, None, None,
    )
    assert (run["rows_store"], run["rows_department"], run["rows_flags"]) == (None, None, None)


def test_run_history_times_are_utc_whatever_the_session_zone(client, use_database, monkeypatch):
    from app.db import session as session_module
    from app.services import grocery_source

    monkeypatch.setenv("PGTZ", "America/Chicago")
    session_module.get_engine().dispose()
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    run = client.get("/health").json()["grocery_pipeline"]["recent_runs"][0]
    assert run["started_at"].endswith("Z")
    assert run["finished_at"].endswith("Z")


def test_recent_runs_are_empty_without_a_run_log(client, use_database):
    with use_database.begin() as conn:
        conn.execute(text("ALTER TABLE ops.pipeline_runs RENAME TO pipeline_runs_x"))
    try:
        resp = client.get("/health")
    finally:
        with use_database.begin() as conn:
            conn.execute(text("ALTER TABLE ops.pipeline_runs_x RENAME TO pipeline_runs"))
    assert resp.status_code == 200
    body = resp.json()
    HealthOut.model_validate(body)
    assert body["grocery_pipeline"]["recent_runs"] == []
    assert body["grocery_pipeline"]["data_through"] == "2025-12-31"


@pytest.mark.parametrize(
    ("now", "on_target", "target"),
    [
        # data_through is 2025-12-31
        (datetime(2026, 1, 1, 14, 59, tzinfo=UTC), True, "2025-12-30"),
        (datetime(2026, 1, 1, 15, 0, tzinfo=UTC), True, "2025-12-31"),
        (datetime(2026, 1, 2, 14, 59, tzinfo=UTC), True, "2025-12-31"),
        (datetime(2026, 1, 2, 15, 0, tzinfo=UTC), False, "2026-01-01"),
    ],
)
def test_on_target_follows_the_cutoff(client, use_database, monkeypatch, now, on_target, target):
    monkeypatch.setattr(summaries, "now", lambda: now)
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["on_target"] is on_target
    assert grocery["target_data_through"] == target
    assert date.fromisoformat(grocery["target_data_through"])


def test_the_run_history_does_not_change_the_existing_fields(client, use_database):
    grocery = client.get("/health").json()["grocery_pipeline"]
    additions = {"recent_runs", "on_target", "target_data_through", "chain_id"}
    assert set(grocery) - additions == {
        "status", "mode", "reason", "data_through", "last_run", "stale", "datasets",
        "served_from", "marts",
    }


# --- the chain and the statements per call --------------------------------


def _set_chain(engine, chain_id, *, status="succeeded") -> int:
    with engine.begin() as conn:
        run_id = grocery_db.record_run(conn, status=status)
        conn.execute(
            text("UPDATE ops.pipeline_runs SET chain_id = :chain WHERE run_id = :run"),
            {"chain": chain_id, "run": run_id},
        )
    return run_id


def test_health_names_the_chain_of_the_latest_successful_run_that_names_one(
    client, use_database, restore_canonical
):
    """The ETL's rule: the database holds the chain of its latest
    successful run that names one. A failed run, or a run without a chain
    (before the column), does not change it."""
    chain = client.get("/health").json()["grocery_pipeline"]["chain_id"]
    assert chain == grocery_db.FIXTURE_CHAIN == "knot-shore"
    _set_chain(use_database, "reference-8")
    _set_chain(use_database, "knot-shore", status="failed")
    _set_chain(use_database, None)
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["chain_id"] == "reference-8"
    assert [r["chain_id"] for r in grocery["recent_runs"][:3]] == [
        None, "knot-shore", "reference-8",
    ]


def test_health_without_the_chain_column_names_no_chain(client, trigger_column):
    body = client.get("/health").json()
    HealthOut.model_validate(body)
    grocery = body["grocery_pipeline"]
    assert grocery["chain_id"] is None
    assert grocery["recent_runs"] and all(r["chain_id"] is None for r in grocery["recent_runs"])


def _statements(client) -> tuple[list[str], int]:
    """The statements and connection checkouts one /health call makes,
    once the engine exists."""
    from sqlalchemy import event

    from app.db.session import get_engine

    client.get("/health")
    engine = get_engine()
    statements: list[str] = []
    checkouts: list[int] = []

    def record(conn, cursor, statement, *_args):
        statements.append(statement)

    def checkout(*_args):
        checkouts.append(1)

    event.listen(engine, "before_cursor_execute", record)
    event.listen(engine.pool, "checkout", checkout)
    try:
        assert client.get("/health").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record)
        event.remove(engine.pool, "checkout", checkout)
    return statements, len(checkouts)


def test_health_reads_the_database_in_three_statements(client, use_database):
    """The data state, everything the grocery half reports (data sets,
    run history, chain, every mart), and the macro half's last refresh,
    which also shows the macro database answers. The summaries' own
    reads are one statement each in the same way."""
    statements, checkouts = _statements(client)
    assert len(statements) == 3, statements
    assert checkouts == 3
