"""Database access for the triage routes.

A second, small pool connects as ``ks_app`` through TRIAGE_DATABASE_URL.
That role owns nothing in the ``triage`` schema and has no BYPASSRLS, so
row-level security always applies to it. Each request runs in one
transaction that first names the user and the request with
``set_config(..., true)``: the settings end with the transaction, so a
pooled connection never carries one user's identity into the next
request. A statement timeout bounds every query.

Before the pool serves its first request it checks the role it connects
as, and refuses to serve triage (503) while that role is, or can act as,
a superuser or a BYPASSRLS role, or owns, or can act as the owner of,
anything in the ``triage`` schema: any of these would let a query step
around row-level security. The ETL's ``triage.grant_app_role()`` refuses
the same role.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from app.core.auth import Principal
from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError

# One row: whether the connected role could step around row-level
# security. Reads only the system catalogs, which every role can read.
ROLE_CHECK_SQL = """
SELECT
    EXISTS (
        SELECT 1 FROM pg_roles r
        WHERE (r.rolsuper OR r.rolbypassrls) AND pg_has_role(current_user, r.oid, 'MEMBER')
    ) AS bypasses,
    EXISTS (
        SELECT 1 FROM pg_namespace n
        WHERE n.nspname = 'triage' AND pg_has_role(current_user, n.nspowner, 'MEMBER')
    ) OR EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'triage' AND pg_has_role(current_user, c.relowner, 'MEMBER')
    ) OR EXISTS (
        SELECT 1 FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace
        WHERE n.nspname = 'triage' AND pg_has_role(current_user, f.proowner, 'MEMBER')
    ) AS owns
"""


def role_problem(conn: Connection) -> str | None:
    """Why the connected role must not serve triage, or None."""
    row = conn.execute(text(ROLE_CHECK_SQL)).one()
    if row.bypasses:
        return ("Triage is not configured: its database role is, or can act as, a superuser "
                "or a role that bypasses row-level security.")
    if row.owns:
        return ("Triage is not configured: its database role owns, or can act as the owner "
                "of, the triage schema.")
    return None


@lru_cache(maxsize=1)
def get_triage_engine() -> Engine:
    """The triage pool, once its role has passed the check. A refusal is
    not cached, so a fixed role is picked up by the next request."""
    settings = get_settings()
    problem = settings.triage_problem
    if problem is not None:
        raise ServiceUnavailableError(problem)
    engine = _create_triage_engine()
    try:
        with engine.connect() as conn:
            problem = role_problem(conn)
    except Exception:
        engine.dispose()
        raise
    if problem is not None:
        engine.dispose()
        raise ServiceUnavailableError(problem)
    return engine


def _create_triage_engine() -> Engine:
    settings = get_settings()
    return create_engine(
        settings.triage_database_url,
        pool_pre_ping=True,
        pool_size=settings.TRIAGE_POOL_SIZE,
        max_overflow=settings.TRIAGE_MAX_OVERFLOW,
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        pool_timeout=settings.DB_POOL_TIMEOUT,
        connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
    )


@contextmanager
def triage_transaction(
    principal: Principal | None, request_id: str | None,
) -> Iterator[Connection]:
    """One transaction as ``principal``, or as no user (every policy then
    denies; only functions that need no user answer). Commits when the
    block ends normally and rolls back on any error."""
    timeout_ms = int(get_settings().TRIAGE_STATEMENT_TIMEOUT_MS)
    with get_triage_engine().begin() as conn:
        conn.execute(
            text(
                "SELECT set_config('app.user_id', :user_id, true), "
                "set_config('app.request_id', :request_id, true), "
                "set_config('statement_timeout', :timeout, true)"
            ),
            {"user_id": principal.user_id if principal else "",
             "request_id": request_id or "", "timeout": f"{timeout_ms}ms"},
        )
        yield conn
