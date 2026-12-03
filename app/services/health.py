"""The grocery half of /health, and the last macro refresh.

Reports the source the grocery endpoints are serving from, the latest
date each data set covers, the latest pipeline run and whether the data
is stale. Database mode reads the landing tables and checks each dbt
mart the summaries read (readable, current, last date); file mode
probes each file. The detection report is always a file. Nothing here returns or
logs a path, a host or a credential.
"""
from __future__ import annotations

from datetime import UTC
from typing import Any

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_engine
from app.models.grocery import pipeline_runs
from app.services import grocery_source, mart_summaries
from app.services.grocery_files import probe_files
from app.services.grocery_repository import DatabaseRepository, FileRepository
from app.services.summaries import freshness

logger = structlog.get_logger(__name__)

DAILY = ("store_daily_metrics", "department_daily_metrics", "anomaly_flags")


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


def _database_datasets(repo: DatabaseRepository) -> dict[str, dict[str, Any]]:
    datasets: dict[str, dict[str, Any]] = {}
    for name in DAILY:
        datasets[name] = {"source": "database", "readable": True,
                          "data_through": repo.window(name)[1]}
    repo.dim_store_rows()
    datasets["dim_stores"] = {"source": "database", "readable": True, "data_through": None}
    report = probe_files()["detection_quality"]
    datasets["detection_quality"] = {**report, "data_through": None}
    return datasets


def grocery_health() -> dict[str, Any]:
    state = grocery_source.resolve_state()
    datasets: dict[str, dict[str, Any]] | None = None
    marts: dict[str, dict[str, Any]] | None = None
    mode = "database"
    if state.is_database:
        try:
            datasets = _database_datasets(DatabaseRepository(get_engine()))
            marts = mart_summaries.health(get_engine())
        except SQLAlchemyError as exc:
            if grocery_source.classify(exc) == "busy":
                raise grocery_source.DatabaseBusyError() from None
            grocery_source.mark_database_failed(exc)
            state = grocery_source.resolve_state()
    if datasets is None or marts is None:
        datasets, marts = _file_datasets(), None
        mode = settings.grocery_data_source
    fresh = freshness(state)
    available = all(d["readable"] for d in datasets.values())
    return {
        "status": "healthy" if available else "unavailable",
        "mode": mode,
        "reason": fresh.reason,
        "data_through": fresh.data_through,
        "last_run": None if fresh.last_run is None else fresh.last_run.model_dump(mode="json"),
        "stale": fresh.stale,
        "datasets": datasets,
        "served_from": _served_from(marts),
        "marts": marts,
    }


def _served_from(marts: dict[str, dict[str, Any]] | None) -> str:
    """What the summaries are served from: "fixture" without the
    database, "mart" when every mart is readable and current, otherwise
    "landing" (at least one summary falls back to the landing tables)."""
    if marts is None:
        return "fixture"
    return "mart" if all(m["current"] for m in marts.values()) else "landing"


def macro_last_refresh(db: Session) -> dict[str, Any] | None:
    """The latest pipeline run that tried to refresh the macro tables:
    its macro_status, run id and finish time (UTC). Runs that skipped
    the macro step or did not record it are passed over. None when the
    database has no ops.pipeline_runs, no such run, or the lookup fails;
    a failed lookup is logged with the error type only and never changes
    the macro status."""
    try:
        present = db.execute(
            text("SELECT to_regclass('ops.pipeline_runs') IS NOT NULL")
        ).scalar_one()
        if not present:
            return None
        row = db.execute(
            select(pipeline_runs.c.run_id, pipeline_runs.c.macro_status,
                   pipeline_runs.c.finished_at)
            .where(pipeline_runs.c.macro_status.is_not(None),
                   pipeline_runs.c.macro_status != "skipped")
            .order_by(pipeline_runs.c.run_id.desc())
            .limit(1)
        ).first()
    except Exception as exc:
        logger.warning("health_macro_refresh_unknown", error_type=type(exc).__name__)
        return None
    if row is None:
        return None
    finished_at = row[2]
    return {
        "status": str(row[1]),
        "run_id": int(row[0]),
        # Written with a Z, like the grocery last_run times.
        "finished_at": None
        if finished_at is None
        else finished_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
