import re
import time
import traceback
import uuid
from typing import Any

import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.routes import (
    anomalies,
    dashboard,
    department_metrics,
    dim_stores,
    insights,
    metrics,
    pipeline,
    series,
    store_metrics,
    summaries,
    triage,
)
from app.core import (
    metrics as _metrics,  # noqa: F401  # register custom counters with the prometheus default registry at startup
)
from app.core.config import GROCERY_FILES, Settings, settings
from app.core.errors import ServiceUnavailableError
from app.core.logging_config import configure_logging
from app.core.masking import mask_message
from app.db.session import get_optional_db
from app.schemas.health import HealthOut
from app.services import grocery_source
from app.services.health import grocery_health, macro_health
from app.services.triage import TriageError

# Configure logging before the app object is used by anything else.
configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)

logger = structlog.get_logger(__name__)
request_logger = structlog.get_logger("api.requests")

# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(
    title=settings.API_TITLE,
    version=settings.API_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

# Canonical UUID format (8-4-4-4-12 lowercase hex). The middleware accepts
# incoming X-Request-ID headers only when they match this shape and are at
# most 36 characters; any other value is replaced with a freshly generated
# UUID. Rejected input is never logged or echoed, since it can be attacker-
# controlled and propagating it would amplify the response and pressure
# structlog contextvars on every request.
_REQUEST_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_REQUEST_ID_MAX_LEN = 36


def _validate_request_id(value: str | None) -> str:
    """Return a valid request ID: the incoming value if it is a well-formed
    canonical UUID, a freshly generated UUID otherwise."""
    if value is not None and len(value) <= _REQUEST_ID_MAX_LEN and _REQUEST_ID_RE.match(value):
        return value
    return str(uuid.uuid4())


_INTERNAL_ERROR_BODY = {"detail": "An internal server error occurred."}


def _log_unhandled(request: Request, exc: Exception) -> None:
    """The type, a masked message and the frames. The traceback is
    formatted here without the exception line, because a rendered
    traceback ends with the raw message, which can name a host or a
    path."""
    logger.error(
        "unhandled_exception",
        method=request.method,
        path=str(request.url.path),
        error=mask_message(str(exc)),
        error_type=type(exc).__name__,
        stack="".join(traceback.format_tb(exc.__traceback__)),
    )


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Per-request boundary logging with request correlation IDs.

    On entry: accept the incoming X-Request-ID header if it is a canonical
    UUID, otherwise generate a fresh one, and bind it to structlog
    contextvars so every log line of the request carries request_id.

    An exception that escapes the route is logged here and turned into
    the fixed 500 body. Handling it inside this middleware, rather than
    leaving it to Starlette's outermost error handler, means the 500 still
    gets the X-Request-ID header, the request log line and, because
    CORSMiddleware wraps this one, the CORS headers.

    On exit: log method, path, status code and elapsed time, echo the
    request ID on the response (and, under /triage, Cache-Control:
    no-store), and clear the contextvars.
    """

    async def dispatch(self, request: Request, call_next):
        request_id = _validate_request_id(request.headers.get("X-Request-ID"))

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            _log_unhandled(request, exc)
            response = JSONResponse(status_code=500, content=_INTERNAL_ERROR_BODY)
        duration_ms = (time.perf_counter() - start) * 1000

        request_logger.info(
            "request_handled",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round(duration_ms, 1),
        )

        response.headers["X-Request-ID"] = request_id
        if request.url.path == "/triage" or request.url.path.startswith("/triage/"):
            # Signed-in answers name a user's workspace: never kept by a
            # browser, the portal or anything between. Errors too.
            response.headers["Cache-Control"] = "no-store"
        structlog.contextvars.clear_contextvars()
        return response


app.add_middleware(RequestLoggingMiddleware)

# CORSMiddleware must be added after other middleware so it runs outermost.
# Controlled by CORS_ORIGINS in .env: use "*" for local dev, explicit
# origins in staging/production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    # The triage routes are called by the portal's server, never by a
    # browser, so cross-origin calls stay read-only and without credentials.
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
    # /dim-stores answers a list, so its source travels in headers that
    # browser code on another origin may read only when listed here.
    expose_headers=["X-Served-From", "X-Data-Through"],
)

# Auto-instrument HTTP request metrics and expose /metrics. Must be
# called after middleware setup; the instrumentator hooks into the
# FastAPI dispatch chain at this point.
Instrumentator().instrument(app).expose(app, endpoint="/metrics")

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(series.router)
app.include_router(metrics.router)
app.include_router(insights.router)
app.include_router(store_metrics.router)
app.include_router(anomalies.router)
app.include_router(dashboard.router)
app.include_router(department_metrics.router)
app.include_router(dim_stores.router)
app.include_router(summaries.router)
app.include_router(pipeline.router)
app.include_router(triage.router)


# ---------------------------------------------------------------------------
# Startup signaling
# ---------------------------------------------------------------------------
# Log where the grocery data comes from the moment the app boots. A service
# that reads the database logs at info; the warning is for a service that
# will really serve the bundled fixtures or a mix of files.
def log_grocery_data_source(cfg: Settings) -> None:
    """Log the grocery data source implied by the settings. Never queries
    the database and never logs the URL."""
    file_sources = {name: cfg.grocery_file(name)[1] for name in GROCERY_FILES}
    if cfg.grocery_database_configured:
        # Whether the database has rows is only known on a request; /health
        # reports it. The files are the fallback if it is empty or down.
        logger.info("grocery_data_source", mode="database", fallback_files=file_sources)
        return
    problem = cfg.database_url_problem
    if cfg.grocery_data_source == "live" and problem is None:
        logger.info("grocery_data_source", mode="live", files=file_sources)
        return
    reason = (
        f"DATABASE_URL is set but unusable: {problem}"
        if problem is not None
        else "one or more *_PATH settings unset or not pointing at a file"
    )
    logger.warning(
        "grocery_data_source",
        mode=cfg.grocery_data_source,
        files=file_sources,
        reason=reason,
    )


log_grocery_data_source(settings)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get(
    "/health",
    tags=["health"],
    response_model=None,
    responses={
        200: {"model": HealthOut, "description": "Healthy or degraded."},
        503: {
            "model": HealthOut,
            "description": "A grocery data set cannot be read, or the database is busy "
            "(reason 'busy', with Retry-After).",
        },
    },
)
def health_check(db: Session | None = Depends(get_optional_db)):
    """
    Component-level health check.

    grocery_pipeline: the source being served (mode "database", or
    "live", "fixture" or "mixed" for the files), why the files are served
    when a database is configured (reason), the latest date covered, the
    latest pipeline run, whether the data is stale, and for each data set
    its source, whether it can be read and the latest date it covers. If
    a data set cannot be read, the grocery status is "unavailable" and the
    response is 503. A busy database (no free connection in time, a
    cancelled statement, a server starting up or full) gives the same
    body shape with reason "busy", served_from and marts null, the macro
    half "unavailable" without a second query, and Retry-After.
    In database mode, marts lists each dbt mart the
    summaries read (readable, current: it covers the latest load, and its
    last date) and served_from says what the summaries come from: "mart"
    when every mart is current, "landing" when at least one summary falls
    back to the landing tables, "fixture" for the files (marts is then
    null). A mart that cannot be read does not change any status.

    chain_id is the chain the database holds (the chain of its latest
    successful run that names one; null for the files). recent_runs
    lists the last seven ops.pipeline_runs rows, newest first (run_id,
    status, macro_status, trigger, chain_id, started_at, finished_at,
    duration_seconds, rows_store, rows_department, rows_flags; times in
    UTC). trigger is what started the run, as the
    platform records it (cloud-scheduler, github-schedule, manual or
    compose-rehearsal); it is null for a run started without one and
    while the database lacks the column; the list is
    empty for the files or when the run log cannot be read.
    target_data_through is the date the data should reach now:
    yesterday in America/Chicago once 09:00 there has passed, the day
    before yesterday until then. on_target says whether data_through
    has reached it (null for the files). Neither changes any status.

    macro_pipeline: "healthy", "unavailable" (database configured but not
    answering; overall status "degraded", still 200) or "not_configured"
    (no database settings; overall status unaffected). last_refresh is
    the latest ops.pipeline_runs row that tried to refresh the macro
    tables (status, run_id, finished_at in UTC), or null when there is
    none, no database answers, or the run log cannot be read. A failed
    refresh does not change any status.

    In database mode a call costs three statements: the data state, one
    for the grocery half and one for the macro half (more only on a
    database the ETL has not yet migrated or built for this release).

    The payload never contains filesystem paths, hosts or credentials.
    """
    grocery = grocery_health()
    grocery_available = grocery["status"] == "healthy"
    busy = grocery["reason"] == grocery_source.REASON_BUSY

    macro: dict[str, Any]
    if db is None:
        macro = {
            "status": "not_configured",
            "reason": settings.database_not_configured_reason,
            "last_refresh": None,
        }
    elif busy:
        # The same database just failed to answer in time; asking again
        # would only make the caller wait twice.
        macro = {"status": "unavailable", "reason": "database busy", "last_refresh": None}
    else:
        macro = macro_health(db)

    if not grocery_available:
        overall_status, http_status = "unhealthy", 503
    elif macro["status"] == "unavailable":
        overall_status, http_status = "degraded", 200
    else:
        overall_status, http_status = "healthy", 200

    headers = {"Retry-After": str(grocery_source.RETRY_AFTER_SECONDS)} if busy else None
    return JSONResponse(
        status_code=http_status,
        headers=headers,
        content=jsonable_encoder({
            "status": overall_status,
            "version": settings.API_VERSION,
            "grocery_pipeline": grocery,
            "macro_pipeline": macro,
        }),
    )


# ---------------------------------------------------------------------------
# Global error handler
# ---------------------------------------------------------------------------

@app.exception_handler(ServiceUnavailableError)
async def service_unavailable_handler(
    request: Request, exc: ServiceUnavailableError
) -> JSONResponse:
    logger.warning(
        "service_unavailable",
        method=request.method,
        path=str(request.url.path),
        reason=exc.reason,
    )
    headers = None if exc.retry_after is None else {"Retry-After": str(exc.retry_after)}
    return JSONResponse(
        status_code=503, content={"detail": exc.reason, **exc.body}, headers=headers
    )


@app.exception_handler(TriageError)
async def triage_error_handler(request: Request, exc: TriageError) -> JSONResponse:
    logger.info(
        "triage_refused", method=request.method, path=str(request.url.path),
        status_code=exc.status, code=exc.code,
    )
    return triage.triage_error_response(exc)


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """A database error that reached a route (the macro endpoints; the
    grocery endpoints fall back to the files themselves). The driver's
    message names the host, so neither it nor the traceback is logged."""
    logger.warning(
        "database_unavailable",
        method=request.method,
        path=str(request.url.path),
        error_type=type(exc).__name__,
    )
    return JSONResponse(status_code=503, content={"detail": "The database is not available."})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Backstop for exceptions raised outside RequestLoggingMiddleware,
    for example in middleware that wraps it."""
    _log_unhandled(request, exc)
    return JSONResponse(status_code=500, content=_INTERNAL_ERROR_BODY)
