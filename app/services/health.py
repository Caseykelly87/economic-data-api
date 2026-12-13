"""The grocery half of /health, and the last macro refresh.

Reports the source the grocery endpoints are serving from, the latest
date each data set covers, the latest pipeline run and whether the data
is stale. Database mode reads the landing tables and checks each dbt
mart the summaries read (readable, current, last date); file mode
probes each file. The detection report is always a file. Nothing here returns or
logs a path, a host or a credential.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_engine
from app.models.grocery import pipeline_runs
from app.services import freshness_target, grocery_source, mart_summaries, summaries
from app.services.grocery_files import probe_files
from app.services.grocery_repository import FileRepository
from app.services.summaries import freshness

logger = structlog.get_logger(__name__)

DAILY = ("store_daily_metrics", "department_daily_metrics", "anomaly_flags")

RECENT_RUNS = 7

# Everything the grocery half reports from the database, in one
# statement: each landing table's last date, that the store dimension
# can be read, the chain the database holds and the run history (both
# from ops.pipeline_runs), then every mart (mart_summaries.health_columns).
_LANDING = """
    (SELECT max(date) FROM grocery.store_daily_metrics) AS store_daily_metrics,
    (SELECT max(date) FROM grocery.department_daily_metrics) AS department_daily_metrics,
    (SELECT max(date) FROM grocery.anomaly_flags) AS anomaly_flags,
    (SELECT count(*) FROM grocery.dim_stores) AS dim_stores"""

# The chain is the ETL's rule: the chain of the latest successful run
# that names one. ``trigger`` (revision 0004) and ``chain_id`` (0005) are
# read as null on a database that has not been migrated yet.
_RUN_LOG = """
    (SELECT {chain_id} FROM ops.pipeline_runs
     WHERE status = 'succeeded' AND {chain_id} IS NOT NULL
     ORDER BY run_id DESC LIMIT 1) AS chain_id,
    (SELECT coalesce(json_agg(r ORDER BY r.run_id DESC), '[]'::json) FROM (
        SELECT run_id, status, macro_status, {trigger} AS trigger, {chain_id} AS chain_id,
               started_at, finished_at,
               EXTRACT(EPOCH FROM (finished_at - started_at)) AS duration_seconds,
               rows_store, rows_department, rows_flags
        FROM ops.pipeline_runs
        ORDER BY run_id DESC
        LIMIT {limit}
    ) AS r) AS recent_runs"""

# The run log as each migration left it, newest first.
_RUN_LOG_COLUMNS = (
    {"trigger": "trigger", "chain_id": "chain_id"},
    {"trigger": "trigger", "chain_id": "NULL::text"},
    {"trigger": "NULL::text", "chain_id": "NULL::text"},
)
_NO_RUN_LOG = """
    NULL::text AS chain_id,
    '[]'::json AS recent_runs"""


def _run_log(columns: dict[str, str]) -> str:
    return _RUN_LOG.format(limit=RECENT_RUNS, **columns)


def _select(*parts: str) -> str:
    return "SELECT " + ",".join(parts)


def _file_datasets() -> dict[str, dict[str, Any]]:
    files = probe_files()
    repo = FileRepository()
    datasets: dict[str, dict[str, Any]] = {}
    for name, probe in files.items():
        entry: dict[str, Any] = {**probe, "data_through": None}
        if name in DAILY and probe["readable"]:
            entry["data_through"] = repo.window(name)[1]
        datasets[name] = entry
    return datasets


def _datasets(row: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    datasets: dict[str, dict[str, Any]] = {
        name: {"source": "database", "readable": True, "data_through": row[name]}
        for name in DAILY
    }
    datasets["dim_stores"] = {"source": "database", "readable": True, "data_through": None}
    report = probe_files()["detection_quality"]
    datasets["detection_quality"] = {**report, "data_through": None}
    return datasets


def _one_row(engine: Engine, sql: str) -> dict[str, Any]:
    with engine.connect() as conn:
        return dict(conn.execute(text(sql)).mappings().one())


def _landing_and_run_log(engine: Engine) -> dict[str, Any]:
    """The landing tables and the run log without the marts, when the
    single statement failed: the run log as each migration left it, then
    none (missing, unreadable). A landing table that cannot be read
    raises, as before."""
    for columns in _RUN_LOG_COLUMNS:
        try:
            return _one_row(engine, _select(_LANDING, _run_log(columns)))
        except ProgrammingError as exc:
            pgcode = getattr(exc.orig, "pgcode", None)
            logger.info("health_run_log_fallback", pgcode=pgcode)
    logger.warning("health_recent_runs_unknown")
    return _one_row(engine, _select(_LANDING, _NO_RUN_LOG))


def _database_health(
    engine: Engine,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]], str | None]:
    """Data sets, marts, run history and chain. One statement when the
    database is on the schema this release reads; otherwise the landing
    tables and run log in one statement (or a few, before the ETL's
    migrations) and each mart on its own."""
    try:
        row = _one_row(
            engine,
            _select(_LANDING, _run_log(_RUN_LOG_COLUMNS[0]), mart_summaries.health_columns()),
        )
        marts = mart_summaries.health_from_row(row)
    except ProgrammingError as exc:
        logger.info("health_single_statement_fallback",
                    pgcode=getattr(exc.orig, "pgcode", None))
        row = _landing_and_run_log(engine)
        marts = mart_summaries.health(engine)
    return _datasets(row), marts, _runs(row["recent_runs"]), row["chain_id"]


def _busy_grocery(state: grocery_source.DataState | None) -> dict[str, Any]:
    """The grocery half while the database is busy (no free connection in
    time, a cancelled statement, a server starting up or full). Nothing was
    read, so every database data set is unreadable and served_from, marts
    and the run history are empty. data_through and last_run come from the
    data state when it was read before the database turned busy."""
    unread = {"source": "database", "readable": False, "data_through": None}
    datasets: dict[str, dict[str, Any]] = {name: dict(unread) for name in DAILY}
    datasets["dim_stores"] = dict(unread)
    datasets["detection_quality"] = {**probe_files()["detection_quality"], "data_through": None}
    fresh = None if state is None else freshness(state)
    data_through = None if fresh is None else fresh.data_through
    last_run = None if fresh is None or fresh.last_run is None else fresh.last_run
    clock = summaries.now()
    return {
        "status": "unavailable",
        "mode": "database",
        "reason": grocery_source.REASON_BUSY,
        "data_through": data_through,
        "last_run": None if last_run is None else last_run.model_dump(mode="json"),
        "stale": True,
        "datasets": datasets,
        "chain_id": None,
        "served_from": None,
        "marts": None,
        "recent_runs": [],
        "on_target": None
        if data_through is None
        else freshness_target.is_on_target(data_through, clock),
        "target_data_through": freshness_target.target_data_through(clock),
    }


def grocery_health() -> dict[str, Any]:
    try:
        state = grocery_source.resolve_state()
    except grocery_source.DatabaseBusyError:
        return _busy_grocery(None)
    datasets: dict[str, dict[str, Any]] | None = None
    marts: dict[str, dict[str, Any]] | None = None
    runs: list[dict[str, Any]] = []
    chain_id: str | None = None
    mode = "database"
    if state.is_database:
        try:
            datasets, marts, runs, chain_id = _database_health(get_engine())
        except SQLAlchemyError as exc:
            if grocery_source.classify(exc) == "busy":
                logger.warning("grocery_database_busy", error_type=type(exc).__name__)
                return _busy_grocery(state)
            grocery_source.mark_database_failed(exc)
            state = grocery_source.resolve_state()
    if datasets is None or marts is None:
        datasets, marts, runs, chain_id = _file_datasets(), None, [], None
        mode = settings.grocery_data_source
    fresh = freshness(state)
    clock = summaries.now()
    target = freshness_target.target_data_through(clock)
    database_mode = marts is not None
    available = all(d["readable"] for d in datasets.values())
    return {
        "status": "healthy" if available else "unavailable",
        "mode": mode,
        "reason": fresh.reason,
        "data_through": fresh.data_through,
        "last_run": None if fresh.last_run is None else fresh.last_run.model_dump(mode="json"),
        "stale": fresh.stale,
        "datasets": datasets,
        "chain_id": chain_id,
        "served_from": _served_from(marts),
        "marts": marts,
        "recent_runs": runs,
        "on_target": (
            freshness_target.is_on_target(fresh.data_through, clock) if database_mode else None
        ),
        "target_data_through": target,
    }


def _utc_z(value: datetime | str | None) -> str | None:
    """A timestamptz (or its JSON text) as UTC written with a Z, like the
    other run times."""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _runs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last RECENT_RUNS rows of ops.pipeline_runs, newest first, as
    the statement returns them (JSON). trigger and chain_id are null on a
    database not yet migrated to them; a missing or unreadable run log
    gives an empty list. Neither changes any status."""
    return [
        {
            "run_id": int(r["run_id"]),
            "status": str(r["status"]),
            "macro_status": r["macro_status"],
            "trigger": r["trigger"],
            "chain_id": r["chain_id"],
            "started_at": _utc_z(r["started_at"]),
            "finished_at": _utc_z(r["finished_at"]),
            "duration_seconds": None
            if r["duration_seconds"] is None
            else round(float(r["duration_seconds"]), 3),
            "rows_store": r["rows_store"],
            "rows_department": r["rows_department"],
            "rows_flags": r["rows_flags"],
        }
        for r in rows
    ]


def _served_from(marts: dict[str, dict[str, Any]] | None) -> str:
    """What the summaries are served from: "fixture" without the
    database, "mart" when every mart is readable and current, otherwise
    "landing" (at least one summary falls back to the landing tables)."""
    if marts is None:
        return "fixture"
    return "mart" if all(m["current"] for m in marts.values()) else "landing"


_MACRO_REFRESH = select(
    pipeline_runs.c.run_id, pipeline_runs.c.macro_status, pipeline_runs.c.finished_at
).where(
    pipeline_runs.c.macro_status.is_not(None), pipeline_runs.c.macro_status != "skipped"
).order_by(pipeline_runs.c.run_id.desc()).limit(1)


def macro_health(db: Session) -> dict[str, Any]:
    """The macro half of /health in one statement: reading the latest
    pipeline run that tried to refresh the macro tables also shows that
    the database answers.

    "healthy" when the database answers, with last_refresh the run's
    macro_status, run id and finish time (UTC), or null when there is no
    such run, no ops.pipeline_runs, or the run log cannot be read (the
    server answered with an error: logged with the error type only; it
    never changes the macro status). "unavailable" when the database does
    not answer."""
    try:
        row = db.execute(_MACRO_REFRESH).first()
    except DBAPIError as exc:
        if getattr(exc.orig, "pgcode", None) is not None:
            logger.warning("health_macro_refresh_unknown", error_type=type(exc).__name__)
            return {"status": "healthy", "last_refresh": None}
        return _macro_unavailable(exc)
    except Exception as exc:
        return _macro_unavailable(exc)
    if row is None:
        return {"status": "healthy", "last_refresh": None}
    return {
        "status": "healthy",
        "last_refresh": {
            "status": str(row[1]),
            "run_id": int(row[0]),
            # Written with a Z, like the grocery last_run times.
            "finished_at": _utc_z(row[2]),
        },
    }


def _macro_unavailable(exc: Exception) -> dict[str, Any]:
    # The driver's message names the host, so only the type is logged.
    logger.warning("health_macro_db_check_failed", error_type=type(exc).__name__)
    return {"status": "unavailable", "reason": "database unreachable", "last_refresh": None}
