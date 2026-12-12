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
from datetime import UTC, date, datetime
from typing import Any, TypeVar

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
    SQLAlchemyError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError
from app.db.session import get_engine
from app.models.grocery import store_daily_metrics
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
REASON_ERROR = "error"
REASON_EMPTY = "empty"

RETRY_AFTER_SECONDS = 5
BUSY_MESSAGE = "The database is busy. Retry shortly."

# Server error codes that mean "busy", not "gone": the statement was
# cancelled (statement_timeout), a lock was not available, the server is
# starting up, or it has no connection slot free.
_BUSY_CODES = frozenset({"57014", "55P03", "57P03", "53300"})

# A refusal while connecting carries no SQLSTATE in the driver error:
# the server's FATAL message is all there is. These are the server's and
# the pooler's wording for "starting up" and "no slot free". The message
# is only matched here; it names the host, so it is never logged.
_BUSY_CONNECT_MESSAGES = (
    "the database system is starting up",
    "the database system is not yet accepting connections",
    "too many connections",
    "sorry, too many clients already",
    "remaining connection slots are reserved",
    "no more connections allowed",
)


def _busy_at_connect(exc: DBAPIError) -> bool:
    message = str(exc.orig).lower()
    return any(marker in message for marker in _BUSY_CONNECT_MESSAGES)


def classify(exc: SQLAlchemyError) -> str:
    """"busy" (pool wait, server-side timeout, or a server that refused
    the connection because it is starting up or full: answer 503 and stay
    on the database), "connection" (the connection could not be made or
    was lost: serve the files) or "other"."""
    if isinstance(exc, PoolTimeoutError):
        return "busy"
    if isinstance(exc, DBAPIError):
        code = getattr(exc.orig, "pgcode", None)
        if code in _BUSY_CODES:
            return "busy"
        if exc.connection_invalidated:
            return "connection"
        if isinstance(exc, OperationalError) and code is None and _busy_at_connect(exc):
            return "busy"
        if isinstance(exc, (OperationalError, InterfaceError)) and code is None:
            return "connection"
    return "other"


def failure_reason(exc: SQLAlchemyError) -> str:
    """The reason to report when ``exc`` sends the service to the files:
    "unreachable" for a lost or missing connection, "error" when the
    database answered with an error (a missing grant, a bad query)."""
    return REASON_UNREACHABLE if classify(exc) == "connection" else REASON_ERROR


class DatabaseBusyError(ServiceUnavailableError):
    """The database is reachable but did not answer in time."""

    def __init__(self) -> None:
        super().__init__(BUSY_MESSAGE, retry_after=RETRY_AFTER_SECONDS)


def _busy(exc: SQLAlchemyError) -> DatabaseBusyError:
    logger.warning("grocery_database_busy", error_type=type(exc).__name__)
    return DatabaseBusyError()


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
_failure_reason: str = REASON_UNREACHABLE


def reset() -> None:
    """Forget a recorded database failure and the one-time URL warning.
    For tests and for settings changes at runtime."""
    global _retry_after, _failure_reason, _url_warning_logged
    with _lock:
        _retry_after = 0.0
        _failure_reason = REASON_UNREACHABLE
        _url_warning_logged = False


def mark_database_failed(exc: BaseException) -> None:
    """Record a failed database call: serve the files and do not try the
    database again for DB_RETRY_AFTER_SECONDS. The log carries the
    exception class and the SQLSTATE, never the message."""
    global _retry_after, _failure_reason
    reason = failure_reason(exc) if isinstance(exc, SQLAlchemyError) else REASON_UNREACHABLE
    with _lock:
        _retry_after = time.monotonic() + get_settings().DB_RETRY_AFTER_SECONDS
        _failure_reason = reason
    sqlstate = getattr(getattr(exc, "orig", None), "pgcode", None)
    logger.warning(
        "grocery_database_unavailable",
        error_type=type(exc).__name__,
        sqlstate=sqlstate,
        reason=reason,
    )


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


def _utc(value: datetime | None) -> datetime | None:
    """A timestamptz in UTC, whatever the session time zone was."""
    return None if value is None else value.astimezone(UTC)


# The data state in one round trip: every grocery request reads it before
# the response cache, so a cache hit costs this statement and nothing else.
_STATE_SQL = text(
    """
    SELECT (SELECT max(date) FROM grocery.store_daily_metrics) AS data_through,
           r.run_id, r.status, r.started_at, r.finished_at
    FROM (SELECT 1) AS one
    LEFT JOIN (
        SELECT run_id, status, started_at, finished_at
        FROM ops.pipeline_runs
        ORDER BY run_id DESC
        LIMIT 1
    ) AS r ON true
    """
)

UNDEFINED_TABLE = "42P01"

StateRow = tuple[date | None, Any, Any, Any, Any]


def _state_without_run_log(conn: Connection) -> StateRow | None:
    """The state when the one-statement read finds a table missing: None
    if the landing table is missing, otherwise its latest date and no run
    (the run log is then the missing table)."""
    landing = conn.execute(
        text("SELECT to_regclass('grocery.store_daily_metrics') IS NOT NULL")
    ).scalar_one()
    if not landing:
        return None
    data_through = conn.execute(select(func.max(store_daily_metrics.c.date))).scalar_one()
    return data_through, None, None, None, None


def _read_state_row(conn: Connection) -> StateRow | None:
    try:
        data_through, run_id, status, started_at, finished_at = conn.execute(_STATE_SQL).one()
    except ProgrammingError as exc:
        # A table is missing (the ETL has not migrated yet). Rare, so the
        # extra round trips are only paid then.
        if getattr(exc.orig, "pgcode", None) != UNDEFINED_TABLE:
            raise
        conn.rollback()
        return _state_without_run_log(conn)
    return data_through, run_id, status, started_at, finished_at


def _database_state() -> DataState | None:
    """The database's state, or None when it has no grocery rows."""
    engine = get_engine()
    with engine.connect() as conn:
        row = _read_state_row(conn)
    if row is None or row[0] is None:
        return None
    data_through, run_id, status, started_at, finished_at = row
    last_run = None
    if run_id is not None:
        last_run = RunInfo(int(run_id), str(status), _utc(started_at), _utc(finished_at))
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


_url_warning_logged = False


def _warn_invalid_url(problem: str) -> None:
    """Log once per process that DATABASE_URL is set but unusable."""
    global _url_warning_logged
    with _lock:
        first = not _url_warning_logged
        _url_warning_logged = True
    if first:
        logger.warning("database_url_invalid", problem=problem, serving="bundled files")


def resolve_state() -> DataState:
    """Decide the source for this request."""
    settings = get_settings()
    if not settings.grocery_database_configured:
        problem = settings.database_url_problem
        if problem is not None:
            _warn_invalid_url(problem)
        return _file_state(REASON_NOT_CONFIGURED)
    with _lock:
        waiting = time.monotonic() < _retry_after
        waiting_reason = _failure_reason
    if waiting:
        return _file_state(waiting_reason)
    try:
        state = _database_state()
    except SQLAlchemyError as exc:
        if classify(exc) == "busy":
            raise _busy(exc) from None
        mark_database_failed(exc)
        return _file_state(failure_reason(exc))
    if state is None:
        return _file_state(REASON_EMPTY)
    return state


def repository_for(state: DataState) -> GroceryRepository:
    if state.is_database:
        return DatabaseRepository(get_engine())
    return FileRepository()


def run(read: Callable[[GroceryRepository, DataState], T]) -> tuple[T, DataState]:
    """Resolve the source and run ``read`` against it. If the database
    connection fails part way, record the failure and answer from the
    files, so a request that started in database mode still gets a full
    response from one source. A busy database (pool wait or statement
    timeout) is a 503 with Retry-After instead: it is still there, and
    switching the public API to the frozen files under load would be
    wrong."""
    state = resolve_state()
    if not state.is_database:
        return read(FileRepository(), state), state
    try:
        return read(repository_for(state), state), state
    except SQLAlchemyError as exc:
        if classify(exc) == "busy":
            raise _busy(exc) from None
        mark_database_failed(exc)
        fallback = _file_state(failure_reason(exc))
        return read(FileRepository(), fallback), fallback
