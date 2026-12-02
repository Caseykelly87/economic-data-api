"""Which data source serves the grocery endpoints, decided per request.

Database mode is on when DATABASE_URL is set and
grocery.store_daily_metrics has rows. Anything else (no URL, a database
that does not answer, missing tables, no rows) serves the files and
says why. After a failed check the database is left alone for
DB_RETRY_AFTER_SECONDS, so an outage costs one connect timeout, not one
per request.

The state carries a token that identifies the data: the latest
ops.pipeline_runs row in database mode, the files' path, size and
modification time in file mode. Cached responses are keyed on it, so a
new or finished run makes the next request recompute.

Nothing here logs or returns the URL, the host or an exception message
(a driver error message names the host); only the exception type.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, TypeVar

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.session import get_engine
from app.models.grocery import pipeline_runs, store_daily_metrics
from app.services.grocery_files import files_token, load_store_metrics_df
from app.services.grocery_repository import (
    DatabaseRepository,
    FileRepository,
    GroceryRepository,
)

logger = structlog.get_logger(__name__)

T = TypeVar("T")

REASON_NOT_CONFIGURED = "not_configured"
REASON_UNREACHABLE = "unreachable"
REASON_EMPTY = "empty"


@dataclass(frozen=True)
class RunInfo:
    run_id: int
    status: str
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class DataState:
    source: str  # "database" or "fixture"
    reason: str | None
    data_through: date | None
    last_run: RunInfo | None
    token: tuple[Any, ...]

    @property
    def is_database(self) -> bool:
        return self.source == "database"


_lock = threading.Lock()
_retry_after: float = 0.0


def reset() -> None:
    """Forget a recorded database failure. For tests and for settings
    changes at runtime."""
    global _retry_after
    with _lock:
        _retry_after = 0.0


def mark_database_failed(exc: BaseException) -> None:
    """Record a failed database call: serve the files and do not try the
    database again for DB_RETRY_AFTER_SECONDS."""
    global _retry_after
    with _lock:
        _retry_after = time.monotonic() + get_settings().DB_RETRY_AFTER_SECONDS
    logger.warning("grocery_database_unavailable", error_type=type(exc).__name__)


def _file_state(reason: str) -> DataState:
    try:
        df = load_store_metrics_df()
        data_through = df["date"].max() if not df.empty else None
    except Exception as exc:
        # A missing or unreadable file: the request that needs the rows
        # fails on its own read; /health reports the file as unreadable.
        logger.warning("grocery_data_through_unknown", error_type=type(exc).__name__)
        data_through = None
    return DataState(
        source="fixture",
        reason=reason,
        data_through=data_through,
        last_run=None,
        token=("fixture", files_token()),
    )


def _database_state() -> DataState | None:
    """The database's state, or None when it has no grocery rows."""
    engine = get_engine()
    with engine.connect() as conn:
        landing, runs = conn.execute(
            text(
                "SELECT to_regclass('grocery.store_daily_metrics') IS NOT NULL, "
                "to_regclass('ops.pipeline_runs') IS NOT NULL"
            )
        ).one()
        if not landing:
            return None
        data_through = conn.execute(select(func.max(store_daily_metrics.c.date))).scalar_one()
        if data_through is None:
            return None
        last_run = None
        if runs:
            row = conn.execute(
                select(
                    pipeline_runs.c.run_id,
                    pipeline_runs.c.status,
                    pipeline_runs.c.started_at,
                    pipeline_runs.c.finished_at,
                )
                .order_by(pipeline_runs.c.run_id.desc())
                .limit(1)
            ).first()
            if row is not None:
                last_run = RunInfo(int(row[0]), str(row[1]), row[2], row[3])
    token: tuple[Any, ...] = (
        "database",
        data_through,
        None if last_run is None else (last_run.run_id, last_run.status, last_run.finished_at),
    )
    return DataState(
        source="database",
        reason=None,
        data_through=data_through,
        last_run=last_run,
        token=token,
    )


def resolve_state() -> DataState:
    """Decide the source for this request."""
    settings = get_settings()
    if not settings.grocery_database_configured:
        return _file_state(REASON_NOT_CONFIGURED)
    with _lock:
        waiting = time.monotonic() < _retry_after
    if waiting:
        return _file_state(REASON_UNREACHABLE)
    try:
        state = _database_state()
    except SQLAlchemyError as exc:
        mark_database_failed(exc)
        return _file_state(REASON_UNREACHABLE)
    if state is None:
        return _file_state(REASON_EMPTY)
    return state


def repository_for(state: DataState) -> GroceryRepository:
    if state.is_database:
        return DatabaseRepository(get_engine())
    return FileRepository()


def run(read: Callable[[GroceryRepository, DataState], T]) -> tuple[T, DataState]:
    """Resolve the source and run ``read`` against it. If the database
    fails part way, record the failure and answer from the files, so a
    request that started in database mode still gets a full response
    from one source."""
    state = resolve_state()
    if not state.is_database:
        return read(FileRepository(), state), state
    try:
        return read(repository_for(state), state), state
    except SQLAlchemyError as exc:
        mark_database_failed(exc)
        fallback = _file_state(REASON_UNREACHABLE)
        return read(FileRepository(), fallback), fallback
