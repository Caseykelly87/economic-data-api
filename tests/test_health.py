"""Tests for GET /health.

The endpoint reports the grocery and macro pipelines separately. The
grocery pipeline drives the overall status and HTTP code: 200 whenever
every grocery file can be read, 503 when any cannot. An unreachable macro
database only downgrades the report to "degraded"; a macro database that
is not configured at all leaves it "healthy".

Each grocery file falls back to its bundled fixture on its own, so the
payload reports every file's actual source and an overall mode of live,
fixture or mixed.
"""
import json
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

import pytest

from app.core.config import GROCERY_FILES, settings

FIXTURES = Path(settings.GROCERY_FIXTURES_DIR)


@pytest.fixture
def live_copies(tmp_path):
    """Copy every bundled grocery file to tmp_path and return
    {setting name: copied path}."""
    paths = {}
    for spec in GROCERY_FILES.values():
        dest = tmp_path / spec.filename
        copyfile(FIXTURES / spec.filename, dest)
        paths[spec.setting] = str(dest)
    return paths


# --- overall status and HTTP code ----------------------------------------

def test_health_healthy_when_both_pipelines_up(client):
    # Default client: bundled fixtures resolve (grocery up) and the mock
    # DB session does not raise (macro up).
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


def test_health_degraded_but_200_when_macro_down_and_grocery_up(client, mock_db):
    mock_db.execute.side_effect = Exception("Connection refused")
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "degraded"


def test_health_returns_503_when_grocery_files_missing(client, tmp_path):
    # Fixtures directory points at an empty directory and no live paths
    # are set, so no grocery file resolves.
    with patch.object(settings, "GROCERY_FIXTURES_DIR", str(tmp_path)):
        resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unhealthy"
    assert resp.json()["macro_pipeline"]["status"] == "healthy"
    from app.schemas.health import HealthOut

    HealthOut.model_validate(resp.json())


@pytest.mark.parametrize("name", sorted(GROCERY_FILES))
def test_health_returns_503_when_one_file_is_unreadable(client, live_copies, name):
    """A file that exists but cannot be parsed (a truncated write, for
    example) must fail the probe, because every request for it would
    fail too."""
    spec = GROCERY_FILES[name]
    broken = Path(live_copies[spec.setting])
    broken.write_bytes(broken.read_bytes()[:20])
    with patch.multiple(settings, **live_copies):
        resp = client.get("/health")
    assert resp.status_code == 503
    files = resp.json()["grocery_pipeline"]["datasets"]
    assert files[name] == {"source": "live", "readable": False, "data_through": None}
    assert all(f["readable"] for n, f in files.items() if n != name)


# --- grocery mode and per-file source --------------------------------------

def test_health_reports_every_file_including_detection_quality(client):
    files = client.get("/health").json()["grocery_pipeline"]["datasets"]
    assert set(files) == {
        "store_daily_metrics",
        "department_daily_metrics",
        "anomaly_flags",
        "dim_stores",
        "detection_quality",
    }


def test_health_mode_is_fixture_when_no_live_paths_set(client):
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["status"] == "healthy"
    assert grocery["mode"] == "fixture"
    assert all(
        (f["source"], f["readable"]) == ("fixture", True) for f in grocery["datasets"].values()
    )


def test_health_mode_is_live_when_every_live_path_resolves(client, live_copies):
    with patch.multiple(settings, **live_copies):
        grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["mode"] == "live"
    assert all(f["source"] == "live" for f in grocery["datasets"].values())


def test_health_mode_is_mixed_when_only_some_live_paths_resolve(client, live_copies):
    with patch.object(settings, "STORE_METRICS_PATH", live_copies["STORE_METRICS_PATH"]):
        grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["mode"] == "mixed"
    assert grocery["datasets"]["store_daily_metrics"]["source"] == "live"
    assert grocery["datasets"]["anomaly_flags"]["source"] == "fixture"


def test_health_reports_fixture_source_for_a_configured_but_missing_live_path(
    client, live_copies, tmp_path
):
    paths = {**live_copies, "DIM_STORES_PATH": str(tmp_path / "missing.parquet")}
    with patch.multiple(settings, **paths):
        grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["mode"] == "mixed"
    assert grocery["datasets"]["dim_stores"]["source"] == "fixture"
    assert grocery["datasets"]["dim_stores"]["readable"] is True


def test_health_payload_contains_no_filesystem_paths(client, live_copies, tmp_path):
    """The portal exposes this payload publicly, so it must not reveal
    where the files live."""
    with patch.multiple(settings, **live_copies):
        text = client.get("/health").text
    assert str(tmp_path) not in text
    assert "fixtures" not in text
    assert "/" not in text.replace("/health", "")


# --- macro pipeline ------------------------------------------------------

def test_health_macro_pipeline_healthy_when_db_reachable(client):
    macro = client.get("/health").json()["macro_pipeline"]
    assert macro == {"status": "healthy", "last_refresh": None}


def test_health_macro_pipeline_unavailable_when_db_down(client, mock_db):
    mock_db.execute.side_effect = Exception("Connection refused")
    macro = client.get("/health").json()["macro_pipeline"]
    assert macro == {
        "status": "unavailable", "reason": "database unreachable", "last_refresh": None,
    }


def _server_error(pgcode: str):
    from sqlalchemy.exc import ProgrammingError

    orig = type("Orig", (Exception,), {"pgcode": pgcode})("permission denied for host db1")
    return ProgrammingError("statement", {}, orig)


def test_a_failed_refresh_lookup_leaves_the_macro_status_alone(client, mock_db):
    """The database answers, but with an error: the run log cannot be read
    (a missing grant, say). The macro pipeline is still healthy, the last
    refresh is unknown, and the log names the error type only."""
    mock_db.execute.side_effect = _server_error("42501")
    with patch("app.services.health.logger") as mock_logger:
        body = client.get("/health").json()
    assert body["status"] == "healthy"
    assert body["macro_pipeline"] == {"status": "healthy", "last_refresh": None}
    warning = mock_logger.warning.call_args
    assert warning.args == ("health_macro_refresh_unknown",)
    assert warning.kwargs == {"error_type": "ProgrammingError"}


def test_the_macro_half_is_one_statement(client, mock_db):
    client.get("/health")
    assert mock_db.execute.call_count == 1


# --- log noise: the probe warning carries no traceback -------------------

def test_health_macro_db_failure_log_carries_no_traceback(client, mock_db):
    """Container health checks call /health every few seconds, and an
    unreachable macro database is a normal state for some deployments, so
    the probe warning carries the error fields but no traceback."""
    mock_db.execute.side_effect = Exception("Connection refused")

    with patch("app.services.health.logger") as mock_logger:
        response = client.get("/health")

    assert response.json()["status"] == "degraded"
    probe_warnings = [
        call for call in mock_logger.warning.call_args_list
        if call.args and call.args[0] == "health_macro_db_check_failed"
    ]
    assert len(probe_warnings) == 1, "expected exactly one DB probe warning"
    kwargs = probe_warnings[0].kwargs
    assert "exc_info" not in kwargs
    assert kwargs["error_type"] == "Exception"
    # A driver's message names the host, so it is not logged.
    assert "error" not in kwargs


@pytest.mark.parametrize(
    "breakage",
    ["scope_covers_other_rules", "missing_scored_rules", "recall_not_a_number"],
)
def test_detection_quality_that_the_endpoint_would_reject_is_not_readable(
    client, live_copies, breakage
):
    """readable means the endpoint can serve the file, so a JSON document
    that parses but fails the endpoint's model must fail the probe."""
    path = Path(live_copies["DETECTION_QUALITY_PATH"])
    doc = json.loads(path.read_text(encoding="utf-8"))
    if breakage == "scope_covers_other_rules":
        doc["scope"]["global_and_false_positive_rate_cover"] = "all_rules"
    elif breakage == "missing_scored_rules":
        del doc["scored_rules"]
    else:
        doc["global"]["recall"] = "high"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with patch.multiple(settings, **live_copies):
        resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["grocery_pipeline"]["datasets"]["detection_quality"] == {
        "source": "live",
        "readable": False,
        "data_through": None,
    }


# --- freshness fields -------------------------------------------------------

def test_health_reports_fixture_freshness_per_data_set(client):
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["reason"] == "not_configured"
    assert grocery["data_through"] == "2025-12-31"
    assert grocery["last_run"] is None
    assert grocery["stale"] is False
    through = {name: d["data_through"] for name, d in grocery["datasets"].items()}
    assert through == {
        "store_daily_metrics": "2025-12-31",
        "department_daily_metrics": "2025-12-31",
        "anomaly_flags": "2025-12-31",
        "dim_stores": None,
        "detection_quality": None,
    }


def test_health_with_an_unreachable_database_serves_fixtures_and_says_why(client, monkeypatch):
    from pydantic import SecretStr

    from app.db import session as session_module
    from app.services import grocery_source

    secret_url = "postgresql://reader:hunter2@127.0.0.1:1/econ_test"
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(secret_url))
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    try:
        resp = client.get("/health")
    finally:
        session_module.get_engine.cache_clear()
        grocery_source.reset()
    assert resp.status_code == 200
    grocery = resp.json()["grocery_pipeline"]
    assert (grocery["mode"], grocery["reason"]) == ("fixture", "unreachable")
    assert grocery["stale"] is True
    assert "hunter2" not in resp.text and "127.0.0.1" not in resp.text


def test_health_writes_run_times_with_z_like_freshness(client, monkeypatch):
    """/health and /freshness both give UTC times as ...Z, not +00:00."""
    from datetime import UTC, date, datetime

    from app.services import grocery_source, health

    run = grocery_source.RunInfo(
        42,
        "succeeded",
        datetime(2026, 12, 2, 11, 5, 12, tzinfo=UTC),
        datetime(2026, 12, 2, 11, 6, 40, tzinfo=UTC),
    )
    state = grocery_source.DataState(
        source="database",
        reason=None,
        data_through=date(2026, 12, 1),
        last_run=run,
        token=("database",),
    )
    monkeypatch.setattr(grocery_source, "resolve_state", lambda: state)
    monkeypatch.setattr(health, "get_engine", lambda: None)
    monkeypatch.setattr(
        health, "_database_health", lambda engine: (health._file_datasets(), {}, [], None)
    )

    last_run = client.get("/health").json()["grocery_pipeline"]["last_run"]
    assert last_run["started_at"] == "2026-12-02T11:05:12Z"
    assert last_run["finished_at"] == "2026-12-02T11:06:40Z"
    freshness = client.get("/freshness").json()["last_run"]
    assert freshness["started_at"] == last_run["started_at"]
    assert freshness["finished_at"] == last_run["finished_at"]


def test_health_in_file_mode_has_no_marts(client):
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert (grocery["served_from"], grocery["marts"]) == ("fixture", None)


def test_health_matches_its_documented_model(client):
    from app.schemas.health import HealthOut

    HealthOut.model_validate(client.get("/health").json())


def test_health_in_file_mode_has_no_run_history_and_no_target_verdict(client, monkeypatch):
    from datetime import UTC, datetime

    from app.services import summaries

    monkeypatch.setattr(summaries, "now", lambda: datetime(2026, 7, 15, 14, 0, tzinfo=UTC))
    grocery = client.get("/health").json()["grocery_pipeline"]
    assert grocery["recent_runs"] == []
    assert grocery["on_target"] is None
    assert grocery["target_data_through"] == "2026-07-14"


def _fake_engine(*errors):
    """An engine whose connections raise each error in turn, then return
    one row: the landing tables' dates and the run log."""
    from contextlib import contextmanager

    from sqlalchemy.exc import ProgrammingError

    calls: list[str] = []
    pending = list(errors)
    run = {
        "run_id": 1, "status": "succeeded", "macro_status": None, "trigger": None,
        "chain_id": None, "started_at": "2026-12-03T04:07:04-06:00", "finished_at": None,
        "duration_seconds": None, "rows_store": None, "rows_department": None,
        "rows_flags": None,
    }

    class Conn:
        def execute(self, statement, *args, **kwargs):
            calls.append(str(statement))
            if pending:
                code = pending.pop(0)
                orig = type("Orig", (Exception,), {"pgcode": code})()
                raise ProgrammingError("statement", {}, orig)
            runs = [] if "'[]'::json AS recent_runs" in str(statement) else [run]

            class Result:
                @staticmethod
                def mappings():
                    return type("M", (), {"one": staticmethod(lambda: {
                        "store_daily_metrics": None, "chain_id": None, "recent_runs": runs,
                    })})()
            return Result()

    class Engine:
        @contextmanager
        def connect(self):
            yield Conn()

    return Engine(), calls


def test_a_run_log_before_the_chain_and_trigger_columns_is_asked_for_again_without_them():
    from app.services import health

    engine, calls = _fake_engine("42703", "42703")
    row = health._landing_and_run_log(engine)
    runs = health._runs(row["recent_runs"])
    assert len(runs) == 1 and runs[0]["trigger"] is None and runs[0]["chain_id"] is None
    assert runs[0]["started_at"] == "2026-12-03T10:07:04Z"
    assert "chain_id AS chain_id" in calls[0]
    assert "NULL::text AS chain_id" in calls[1] and "trigger AS trigger" in calls[1]
    assert "NULL::text AS trigger" in calls[2]


@pytest.mark.parametrize("code", ["42P01", "42501", None])
def test_a_run_log_that_cannot_be_read_gives_an_empty_history(code):
    from app.services import health

    engine, calls = _fake_engine(code, code, code)
    row = health._landing_and_run_log(engine)
    assert (health._runs(row["recent_runs"]), row["chain_id"]) == ([], None)
    assert len(calls) == 4


# --- a busy database ------------------------------------------------------

def _busy_health(client, monkeypatch, *, busy_at_state: bool):
    """GET /health with the database busy when the data state is read, or
    after it, while the health statement runs."""
    from datetime import UTC, date, datetime

    from pydantic import SecretStr
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from app.services import grocery_source, health

    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr("postgresql://u@db.example/econ"))
    grocery_source.reset()
    if busy_at_state:
        monkeypatch.setattr(
            grocery_source, "_database_state", lambda: (_ for _ in ()).throw(PoolTimeout("full"))
        )
    else:
        run = grocery_source.RunInfo(
            7, "succeeded", datetime(2026, 12, 2, 11, 5, tzinfo=UTC),
            datetime(2026, 12, 2, 11, 6, tzinfo=UTC),
        )
        state = grocery_source.DataState(
            source="database", reason=None, data_through=date(2026, 12, 1),
            last_run=run, token=("database",),
        )
        monkeypatch.setattr(grocery_source, "_database_state", lambda: state)
        monkeypatch.setattr(health, "get_engine", lambda: None)

        def busy(engine):
            raise PoolTimeout("full")

        monkeypatch.setattr(health, "_database_health", busy)
    try:
        return client.get("/health")
    finally:
        grocery_source.reset()


@pytest.mark.parametrize("busy_at_state", [True, False], ids=["state", "health-statement"])
def test_a_busy_database_gives_a_documented_health_body(client, monkeypatch, busy_at_state):
    from app.schemas.health import HealthOut

    resp = _busy_health(client, monkeypatch, busy_at_state=busy_at_state)

    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "5"
    body = HealthOut.model_validate(resp.json())
    assert body.status == "unhealthy"
    grocery = body.grocery_pipeline
    assert (grocery.status, grocery.mode, grocery.reason) == ("unavailable", "database", "busy")
    assert grocery.served_from is None and grocery.marts is None
    assert all(
        not d.readable for name, d in grocery.datasets.items() if d.source == "database"
    )
    assert "db.example" not in resp.text


def test_a_busy_health_statement_keeps_what_the_data_state_read(client, monkeypatch):
    grocery = _busy_health(client, monkeypatch, busy_at_state=False).json()["grocery_pipeline"]
    assert grocery["data_through"] == "2026-12-01"
    assert grocery["last_run"]["run_id"] == 7


def test_a_busy_database_is_not_asked_again_for_the_macro_half(client, monkeypatch, mock_db):
    resp = _busy_health(client, monkeypatch, busy_at_state=True)
    assert resp.json()["macro_pipeline"]["status"] == "unavailable"
    mock_db.execute.assert_not_called()
