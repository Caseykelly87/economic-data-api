"""The grocery half of /health.

Reports the source the grocery endpoints are serving from, the latest
date each data set covers, the latest pipeline run and whether the data
is stale. Database mode reads the landing tables; file mode probes each
file. The detection report is always a file. Nothing here returns or
logs a path, a host or a credential.
"""
from __future__ import annotations

from typing import Any

import structlog
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.db.session import get_engine
from app.services import grocery_source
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
    mode = "database"
    if state.is_database:
        try:
            datasets = _database_datasets(DatabaseRepository(get_engine()))
        except SQLAlchemyError as exc:
            if grocery_source.classify(exc) == "busy":
                raise grocery_source.DatabaseBusyError() from None
            grocery_source.mark_database_failed(exc)
            state = grocery_source.resolve_state()
    if datasets is None:
        datasets = _file_datasets()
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
    }
