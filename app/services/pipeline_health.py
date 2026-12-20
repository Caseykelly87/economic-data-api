"""/health/pipeline: the run history, freshness, mart builds and table
row counts behind the portal's pipeline health page.

Read only from what the pipeline already writes: ops.pipeline_runs (the
ETL's run log), marts.mart_builds (one row per serving mart, written by
its dbt build), the landing tables, the marts, and ops.dbt_builds and
ops.dbt_test_results (each dbt build's results, recorded by the ETL
after the build). Database mode runs a
few short statements; a run log of an earlier shape is read with null
for the columns it lacks, and a table or mart that cannot be read is
reported as such without failing the answer. When the files are served
there is no run log, so the lists are empty and the answer says why.

The default answer is cached per data token (the latest run and data
date) for CACHE_SECONDS, because a mart's build row is written after its run has
finished and so does not change the token. Nothing here returns or logs a
host, a path or a credential, or the run log's free-text detail column.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from app.db.session import get_engine
from app.models.grocery import LANDING_TABLES, MART_TABLES
from app.services import freshness_target, grocery_source, mart_summaries, response_cache, summaries

logger = structlog.get_logger(__name__)

DEFAULT_RUNS = 30
MAX_RUNS = 100
CACHE_SECONDS = 60.0

# The run log as each ETL migration left it, newest first: revision 0005
# added chain_id and 0004 trigger.
_RUN_COLUMNS = (
    {"trigger": "trigger", "chain_id": "chain_id"},
    {"trigger": "trigger", "chain_id": "NULL::text"},
    {"trigger": "NULL::text", "chain_id": "NULL::text"},
)

_RUNS_SQL = """
    SELECT run_id, status, macro_status, {trigger} AS trigger, {chain_id} AS chain_id,
           started_at, finished_at,
           EXTRACT(EPOCH FROM (finished_at - started_at)) AS duration_seconds,
           business_date_from, business_date_to, rows_store, rows_department, rows_flags
    FROM ops.pipeline_runs
    ORDER BY run_id DESC
    LIMIT :limit"""

_CHAIN_SQL = """
    SELECT {chain_id} AS chain_id FROM ops.pipeline_runs
    WHERE status = 'succeeded' AND {chain_id} IS NOT NULL
    ORDER BY run_id DESC LIMIT 1"""

_TOTALS_SQL = """
    WITH last_success AS (
        SELECT run_id, finished_at FROM ops.pipeline_runs
        WHERE status = 'succeeded' ORDER BY run_id DESC LIMIT 1
    )
    SELECT count(*) AS runs,
           count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
           count(*) FILTER (WHERE status = 'failed') AS failed,
           count(*) FILTER (WHERE status = 'running') AS running,
           min(started_at) AS first_started_at,
           (SELECT finished_at FROM last_success) AS last_succeeded_at,
           count(*) FILTER (
               WHERE status = 'failed'
                 AND run_id > coalesce((SELECT run_id FROM last_success), 0)
           ) AS failed_since_last_success
    FROM ops.pipeline_runs"""

_BUILDS_SQL = "SELECT mart_name, source_load_id, built_at FROM marts.mart_builds"

DBT_BUILDS = 10

_DBT_BUILDS_SQL = """
    SELECT build_id, started_at, finished_at, status, load_id,
           tests_pass, tests_warn, tests_fail, tests_error, tests_skipped,
           models_ok, models_error, models_skipped
    FROM ops.dbt_builds
    ORDER BY build_id DESC
    LIMIT :limit"""

_DBT_PROBLEMS_SQL = """
    SELECT test_name, model, status, failures
    FROM ops.dbt_test_results
    WHERE build_id = :build_id AND status IN ('warn', 'fail', 'error')
    ORDER BY CASE status WHEN 'error' THEN 0 WHEN 'fail' THEN 1 ELSE 2 END, test_name"""

_DBT_COUNTS = (
    "tests_pass", "tests_warn", "tests_fail", "tests_error", "tests_skipped",
    "models_ok", "models_error", "models_skipped",
)

# Every table the API reads, with the layer it belongs to.
COUNTED_TABLES: tuple[tuple[str, str], ...] = (
    *((f"{t.schema}.{t.name}", "landing") for t in LANDING_TABLES),
    *((f"{t.schema}.{t.name}", "mart") for t in MART_TABLES),
)


def _utc(value: datetime | None) -> datetime | None:
    return None if value is None else value.astimezone(UTC)


def _rows(engine: Engine, sql: str, params: Mapping[str, Any] | None = None) -> list[Any]:
    with engine.connect() as conn:
        return list(conn.execute(text(sql), dict(params or {})).mappings().all())


def _pgcode(exc: ProgrammingError) -> str | None:
    return getattr(exc.orig, "pgcode", None)


def _run_log(engine: Engine, limit: int) -> tuple[list[dict[str, Any]], str | None] | None:
    """The newest ``limit`` runs and the database's chain, trying each
    shape of the run log in turn; None when no shape can be read (no run
    log, or no grant)."""
    for columns in _RUN_COLUMNS:
        try:
            rows = _rows(engine, _RUNS_SQL.format(**columns), {"limit": limit})
            chain = _rows(engine, _CHAIN_SQL.format(**columns))
        except ProgrammingError as exc:
            logger.info("pipeline_health_run_log_fallback", pgcode=_pgcode(exc))
            continue
        runs = [
            {
                "run_id": int(r["run_id"]),
                "status": str(r["status"]),
                "macro_status": r["macro_status"],
                "trigger": r["trigger"],
                "chain_id": r["chain_id"],
                "started_at": _utc(r["started_at"]),
                "finished_at": _utc(r["finished_at"]),
                "duration_seconds": None
                if r["duration_seconds"] is None
                else round(float(r["duration_seconds"]), 3),
                "business_date_from": r["business_date_from"],
                "business_date_to": r["business_date_to"],
                "rows_store": r["rows_store"],
                "rows_department": r["rows_department"],
                "rows_flags": r["rows_flags"],
            }
            for r in rows
        ]
        return runs, (str(chain[0]["chain_id"]) if chain else None)
    logger.warning("pipeline_health_run_log_unknown")
    return None


def _totals(engine: Engine) -> dict[str, Any]:
    row = _rows(engine, _TOTALS_SQL)[0]
    return {
        "runs": int(row["runs"]),
        "succeeded": int(row["succeeded"]),
        "failed": int(row["failed"]),
        "running": int(row["running"]),
        "first_started_at": _utc(row["first_started_at"]),
        "last_succeeded_at": _utc(row["last_succeeded_at"]),
        "failed_since_last_success": int(row["failed_since_last_success"]),
    }


def _builds(engine: Engine) -> dict[str, Mapping[str, Any]]:
    """marts.mart_builds by mart; empty when it does not exist yet or
    cannot be read."""
    try:
        return {str(r["mart_name"]): r for r in _rows(engine, _BUILDS_SQL)}
    except ProgrammingError as exc:
        logger.info("pipeline_health_builds_unknown", pgcode=_pgcode(exc))
        return {}


def _marts(engine: Engine) -> list[dict[str, Any]]:
    state = mart_summaries.health(engine)
    builds = _builds(engine)
    out = []
    for name, mart in state.items():
        build = builds.get(name)
        out.append(
            {
                "name": name,
                "readable": mart["readable"],
                "current": mart["current"],
                "data_through": mart["data_through"],
                "source_load_id": None
                if build is None or build["source_load_id"] is None
                else int(build["source_load_id"]),
                "built_at": None if build is None else _utc(build["built_at"]),
            }
        )
    return out


def _count(engine: Engine, table: str) -> int | None:
    try:
        return int(_rows(engine, f"SELECT count(*) AS n FROM {table}")[0]["n"])
    except ProgrammingError as exc:
        logger.info("pipeline_health_table_unreadable", table=table, pgcode=_pgcode(exc))
        return None


def _tables(engine: Engine) -> list[dict[str, Any]]:
    """count(*) of every table the API reads: one statement, or one per
    table when a table is missing or cannot be read."""
    labels = [f"t{i}" for i in range(len(COUNTED_TABLES))]
    sql = "SELECT " + ", ".join(
        f"(SELECT count(*) FROM {table}) AS {label}"
        for (table, _layer), label in zip(COUNTED_TABLES, labels, strict=True)
    )
    try:
        row = _rows(engine, sql)[0]
        counts: list[int | None] = [int(row[label]) for label in labels]
    except ProgrammingError as exc:
        logger.info("pipeline_health_counts_fallback", pgcode=_pgcode(exc))
        counts = [_count(engine, table) for table, _layer in COUNTED_TABLES]
    return [
        {"table": table, "layer": layer, "rows": n}
        for (table, layer), n in zip(COUNTED_TABLES, counts, strict=True)
    ]


def _dbt(engine: Engine) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None]:
    """The newest recorded dbt builds and the problem tests of the newest,
    from the ETL's ops.dbt_builds and ops.dbt_test_results. Both None on a
    database without those tables (before the ETL's revision 0007) or
    when they cannot be read."""
    try:
        rows = _rows(engine, _DBT_BUILDS_SQL, {"limit": DBT_BUILDS})
        problems = (
            _rows(engine, _DBT_PROBLEMS_SQL, {"build_id": rows[0]["build_id"]}) if rows else []
        )
    except ProgrammingError as exc:
        logger.info("pipeline_health_dbt_results_unknown", pgcode=_pgcode(exc))
        return None, None
    builds = [
        {
            "build_id": int(r["build_id"]),
            "started_at": _utc(r["started_at"]),
            "finished_at": _utc(r["finished_at"]),
            "status": str(r["status"]),
            "load_id": None if r["load_id"] is None else int(r["load_id"]),
            **{name: int(r[name]) for name in _DBT_COUNTS},
        }
        for r in rows
    ]
    return builds, [
        {
            "test_name": str(p["test_name"]),
            "model": p["model"],
            "status": str(p["status"]),
            "failures": None if p["failures"] is None else int(p["failures"]),
        }
        for p in problems
    ]


def _database_part(engine: Engine, limit: int) -> dict[str, Any]:
    log = _run_log(engine, limit)
    runs, chain_id = ([], None) if log is None else log
    return {
        "runs": runs,
        "chain_id": chain_id,
        "run_totals": None if log is None else _totals(engine),
        "marts": _marts(engine),
        "tables": _tables(engine),
        **dict(zip(("dbt_builds", "dbt_problems"), _dbt(engine), strict=True)),
    }


_FILES_PART: dict[str, Any] = {
    "runs": [],
    "chain_id": None,
    "run_totals": None,
    "marts": None,
    "tables": None,
    "dbt_builds": None,
    "dbt_problems": None,
}


def pipeline_health(limit: int = DEFAULT_RUNS) -> dict[str, Any]:
    """The /health/pipeline answer. A busy database raises
    DatabaseBusyError (503 with Retry-After); a database that fails
    otherwise is recorded as failed, as on every grocery endpoint, and
    the answer says the files are served."""
    state = grocery_source.resolve_state()
    part: dict[str, Any] | None = None
    # Only the default request is cached, so a caller cannot fill the
    # summaries' cache with one entry per value of ``runs``.
    cacheable = limit == DEFAULT_RUNS
    if state.is_database:
        if cacheable:
            cached = response_cache.get(("pipeline_health", state.token))
            if isinstance(cached, dict):
                return cached
        try:
            part = _database_part(get_engine(), limit)
        except SQLAlchemyError as exc:
            if grocery_source.classify(exc) == "busy":
                raise grocery_source.busy_error(exc) from None
            grocery_source.mark_database_failed(exc)
            state = grocery_source.resolve_state()
    fresh = summaries.freshness(state)
    clock = summaries.now()
    database = part is not None
    body = {
        "source": fresh.source,
        "reason": fresh.reason,
        "as_of": fresh.as_of,
        "data_through": fresh.data_through,
        "target_data_through": freshness_target.target_data_through(clock),
        "on_target": freshness_target.is_on_target(fresh.data_through, clock)
        if database
        else None,
        "stale": fresh.stale,
        **(part if part is not None else _FILES_PART),
    }
    if database and cacheable:
        response_cache.put(("pipeline_health", state.token), body, ttl=CACHE_SECONDS)
    return body
