"""Exception triage for signed-in users.

Every route answers 404 while TRIAGE_ENABLED is off, and every route but
GET /triage/demo/capacity needs a valid session token (``Authorization:
Bearer``). Every answer carries ``Cache-Control: no-store``. A user works in their one live
workspace: the main workspace for its members, or a demo sandbox started
with POST /triage/demo. Viewers read; analysts also acknowledge, set a
status and add notes. Every change is recorded in the audit log by the
database itself.

Errors carry ``detail`` and a stable ``code``: 401 (no or bad token),
403 forbidden, 404 not_found or no_workspace, 409 stale (with
``current``), limit_reached or already_member, 422 invalid, 429
demo_full (with Retry-After), 503 busy or not configured.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, TypeVar

import structlog
from fastapi import APIRouter, Body, Depends, Path, Query
from fastapi.responses import JSONResponse

from app.api.routes.anomalies import SeverityLiteral
from app.core.auth import Principal, require_user, triage_enabled
from app.db.triage_session import triage_transaction
from app.schemas.triage import (
    DemoCapacityOut,
    DemoOut,
    MeOut,
    NoteCreatedOut,
    NoteIn,
    OrphansOut,
    StatusChangeIn,
    TriagedExceptionChangeOut,
    TriagedExceptionDetailOut,
    TriagedExceptionsOut,
    TriageErrorOut,
    TriageStatus,
)
from app.services import response_cache
from app.services import triage as svc

router = APIRouter(prefix="/triage", tags=["triage"])

T = TypeVar("T")

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "No session token, or one that is not accepted."},
    403: {"model": TriageErrorOut, "description": "The user's role does not allow this."},
    404: {"model": TriageErrorOut,
          "description": "Triage is off, no such exception, or no workspace."},
    503: {"description": "Triage is not configured, or the database or the sign-in keys "
                         "cannot be reached."},
}
CHANGE_ERRORS: dict[int | str, dict[str, Any]] = {
    **ERRORS,
    409: {"model": TriageErrorOut,
          "description": "stale (with current) or limit_reached."},
}

FlagDate = Annotated[date, Path(description="The flag's date (YYYY-MM-DD)")]
StoreId = Annotated[int, Path(ge=1, le=2_147_483_647, description="The flag's store")]
RuleId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_]{1,64}$", description="The flag's rule")]


def _request_id() -> str | None:
    value = structlog.contextvars.get_contextvars().get("request_id")
    return value if isinstance(value, str) else None


def _run(principal: Principal, work: Callable[[Any], T]) -> T:
    with triage_transaction(principal, _request_id()) as conn:
        return work(conn)


@router.get("/me", response_model=MeOut, responses=ERRORS)
def me(principal: Principal = Depends(require_user)):
    """The signed-in user and their live workspaces with their role."""
    return _run(principal, lambda conn: {
        "user_id": principal.user_id, "workspaces": svc.workspaces(conn),
    })


@router.get("/exceptions", response_model=TriagedExceptionsOut, responses=ERRORS)
def list_exceptions(
    principal: Principal = Depends(require_user),
    start_date: date | None = Query(default=None, description="Flags on or after this date"),
    end_date: date | None = Query(default=None, description="Flags on or before this date"),
    severity: SeverityLiteral | None = Query(default=None, description="info, warning or critical"),
    rule_id: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_]{1,64}$"),
    store_id: int | None = Query(default=None, ge=1, le=2_147_483_647),
    status: TriageStatus | None = Query(
        default=None, description="Only flags in this triage status (untouched flags are open)",
    ),
    limit: int = Query(default=50, ge=1, le=svc.LIST_CAP),
    offset: int = Query(default=0, ge=0, le=100_000),
):
    """The workspace's view of marts.exception_list, newest first: each
    flag with its triage status, acknowledgement, version and note count.
    The same filters as /summary/exceptions, plus status."""
    def work(conn):
        return svc.list_exceptions(
            conn, svc.workspace(conn), start_date=start_date, end_date=end_date,
            severity=severity, rule_id=rule_id, store_id=store_id, status=status,
            limit=limit, offset=offset,
        )
    return _run(principal, work)


@router.get(
    "/exceptions/{flag_date}/{store_id}/{rule_id}",
    response_model=TriagedExceptionDetailOut, responses=ERRORS,
)
def get_exception(
    flag_date: FlagDate, store_id: StoreId, rule_id: RuleId,
    principal: Principal = Depends(require_user),
):
    """One flag with its triage state, notes (oldest first) and audit
    trail."""
    return _run(principal, lambda conn: svc.get_detail(
        conn, svc.workspace(conn), flag_date, store_id, rule_id,
    ))


@router.post(
    "/exceptions/{flag_date}/{store_id}/{rule_id}/acknowledge",
    response_model=TriagedExceptionChangeOut, responses=CHANGE_ERRORS,
)
def acknowledge(
    flag_date: FlagDate, store_id: StoreId, rule_id: RuleId,
    principal: Principal = Depends(require_user),
):
    """Acknowledge the flag as the signed-in user (analyst). The first
    acknowledgement stays; doing it again changes nothing."""
    return _run(principal, lambda conn: {"exception": svc.acknowledge(
        conn, svc.workspace(conn), flag_date, store_id, rule_id,
    )})


@router.put(
    "/exceptions/{flag_date}/{store_id}/{rule_id}/status",
    response_model=TriagedExceptionChangeOut, responses=CHANGE_ERRORS,
)
def change_status(
    flag_date: FlagDate, store_id: StoreId, rule_id: RuleId,
    change: StatusChangeIn = Body(...),
    principal: Principal = Depends(require_user),
):
    """Set the status (analyst). Send the version last read (0 for a flag
    never changed); if someone changed it since, the answer is 409 stale
    with the state now in ``current`` and nothing is written."""
    return _run(principal, lambda conn: {"exception": svc.change_status(
        conn, svc.workspace(conn), flag_date, store_id, rule_id, change.status, change.version,
    )})


@router.post(
    "/exceptions/{flag_date}/{store_id}/{rule_id}/notes",
    response_model=NoteCreatedOut, status_code=201, responses=CHANGE_ERRORS,
)
def add_note(
    flag_date: FlagDate, store_id: StoreId, rule_id: RuleId,
    note: NoteIn = Body(...),
    principal: Principal = Depends(require_user),
):
    """Add a note of 1 to 1,000 characters (analyst). Notes cannot be
    changed or deleted."""
    return _run(principal, lambda conn: svc.add_note(
        conn, svc.workspace(conn), flag_date, store_id, rule_id, note.body,
    ))


@router.get("/orphans", response_model=OrphansOut, responses=ERRORS)
def orphans(principal: Principal = Depends(require_user)):
    """Triage rows of the workspace whose flag the mart no longer holds (a
    rule changed or a date was reloaded). They are kept, not deleted."""
    return _run(principal, lambda conn: svc.orphans(conn, svc.workspace(conn)))


# A visitor asks before signing up, so this needs no token; the answer is
# kept for a few seconds so that it cannot tie up the triage pool.
DEMO_CAPACITY_TTL_SECONDS = 5


@router.get(
    "/demo/capacity", response_model=DemoCapacityOut,
    responses={
        404: {"model": TriageErrorOut, "description": "Triage is off."},
        503: {"description": "Triage is not configured, or the database cannot be reached."},
    },
)
def demo_capacity(_: None = Depends(triage_enabled)):
    """Whether a demo can start now, so the portal can say the demo is
    full before it creates a sign-in account. Needs no session token."""
    def build() -> dict[str, Any]:
        with triage_transaction(None, _request_id()) as conn:
            return svc.demo_capacity(conn)

    return response_cache.get_or_build(
        ("triage", "demo_capacity"), build, ttl=DEMO_CAPACITY_TTL_SECONDS,
    )


@router.post(
    "/demo", response_model=DemoOut,
    responses={
        **ERRORS,
        409: {"model": TriageErrorOut, "description": "already_member"},
        429: {"model": TriageErrorOut, "description": "demo_full, with Retry-After."},
    },
)
def start_demo(principal: Principal = Depends(require_user)):
    """Start a demo: a sandbox workspace for this user, as its analyst,
    seeded with a few recent flags and two notes, that expires after 24
    hours. Calling it again while the demo is live returns the same
    workspace."""
    return _run(principal, svc.start_demo)


def triage_error_response(exc: svc.TriageError) -> JSONResponse:
    content: dict[str, Any] = {"detail": exc.detail, "code": exc.code}
    if exc.current is not None:
        content["current"] = TriageErrorOut(
            detail=exc.detail, code=exc.code, current=exc.current,  # type: ignore[arg-type]
        ).model_dump(mode="json")["current"]
    headers = None if exc.retry_after is None else {"Retry-After": str(exc.retry_after)}
    return JSONResponse(status_code=exc.status, content=content, headers=headers)
