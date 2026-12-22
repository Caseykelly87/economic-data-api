"""Exception triage: reads and writes against the ``triage`` schema.

Every function takes a connection from ``triage_transaction``, so it runs
as ``ks_app`` with the user set; row-level security, column grants and
triggers in the database decide what is allowed, and the checks here
only turn the database's answers into clear HTTP responses. Database
errors with a SQLSTATE the triage schema defines are mapped by
``translate``; anything else reaches the generic 503 handler.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

LIST_CAP = 200


class TriageError(Exception):
    """An answer for the client: HTTP status, a stable code and a fixed
    message that never repeats database text."""

    def __init__(
        self, status: int, code: str, detail: str, *, retry_after: int | None = None,
        current: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.retry_after = retry_after
        self.current = current


# SQLSTATE -> (HTTP status, code, message, Retry-After)
_SQLSTATES: dict[str, tuple[int, str, str, int | None]] = {
    "42501": (403, "forbidden", "Your role in this workspace does not allow that.", None),
    "KS001": (409, "limit_reached", "This demo workspace has reached one of its limits.", None),
    "KS002": (429, "demo_full", "Every demo workspace is in use. Try again later.", 3600),
    "KS003": (404, "not_found", "There is no such exception.", None),
    "KS004": (409, "already_member", "You already have a workspace.", None),
    "22023": (422, "invalid", "That change is not allowed.", None),
    "23505": (409, "stale", "Someone else changed this exception first.", None),
    "57014": (503, "busy", "The database took too long. Try again.", 5),
}


@contextmanager
def translate() -> Iterator[None]:
    """Turn a database error the triage schema defines into a TriageError."""
    try:
        yield
    except DBAPIError as exc:
        code = getattr(exc.orig, "pgcode", None)
        mapped = _SQLSTATES.get(code or "")
        if mapped is None:
            raise
        status, name, detail, retry_after = mapped
        raise TriageError(status, name, detail, retry_after=retry_after) from None


def workspace(conn: Connection) -> dict[str, Any]:
    """The user's live workspace, or 404 no_workspace."""
    found = workspaces(conn)
    if not found:
        raise TriageError(404, "no_workspace", "You are not a member of a workspace yet.")
    return found[0]


def workspaces(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(text(
        """
        SELECT w.workspace_id, w.kind, m.role, w.expires_at
        FROM triage.members AS m
        JOIN triage.workspaces AS w ON w.workspace_id = m.workspace_id
        WHERE m.user_id = triage.current_user_id()
        ORDER BY (w.kind = 'main') DESC, w.created_at DESC
        """
    )).mappings().all()
    return [dict(r) for r in rows]


def require_analyst(ws: dict[str, Any]) -> None:
    if ws["role"] != "analyst":
        raise TriageError(403, "forbidden", "Only an analyst can change triage.")


_ROW_SELECT = """
    SELECT e.date, e.store_id, s.store_name, e.rule_id, e.actual_value, e.expected_low,
           e.expected_high, e.distance_from_band, e.severity_score, e.severity_level,
           coalesce(t.status, 'open') AS status, t.acknowledged_by, t.acknowledged_at,
           t.updated_by, t.updated_at, coalesce(t.version, 0) AS version,
           (SELECT count(*) FROM triage.exception_notes AS n
            WHERE n.workspace_id = :ws AND n.flag_date = e.date
              AND n.store_id = e.store_id AND n.rule_id = e.rule_id) AS note_count
    FROM marts.exception_list AS e
    LEFT JOIN marts.dim_store AS s ON s.store_id = e.store_id
    LEFT JOIN triage.exception_triage AS t
        ON t.workspace_id = :ws AND t.flag_date = e.date
       AND t.store_id = e.store_id AND t.rule_id = e.rule_id
"""

_FILTERS = """
    WHERE (CAST(:start_date AS date) IS NULL OR e.date >= :start_date)
      AND (CAST(:end_date AS date) IS NULL OR e.date <= :end_date)
      AND (CAST(:severity AS text) IS NULL OR e.severity_level = :severity)
      AND (CAST(:rule_id AS text) IS NULL OR e.rule_id = :rule_id)
      AND (CAST(:store_id AS bigint) IS NULL OR e.store_id = :store_id)
      AND (CAST(:status AS text) IS NULL OR coalesce(t.status, 'open') = :status)
"""


def list_exceptions(
    conn: Connection, ws: dict[str, Any], *, start_date: date | None, end_date: date | None,
    severity: str | None, rule_id: str | None, store_id: int | None, status: str | None,
    limit: int, offset: int,
) -> dict[str, Any]:
    params = {
        "ws": ws["workspace_id"], "start_date": start_date, "end_date": end_date,
        "severity": severity, "rule_id": rule_id, "store_id": store_id, "status": status,
        "limit": limit, "offset": offset,
    }
    total = conn.execute(text(
        """
        SELECT count(*) FROM marts.exception_list AS e
        LEFT JOIN triage.exception_triage AS t
            ON t.workspace_id = :ws AND t.flag_date = e.date
           AND t.store_id = e.store_id AND t.rule_id = e.rule_id
        """ + _FILTERS
    ), params).scalar_one()
    items = conn.execute(text(
        _ROW_SELECT + _FILTERS
        + " ORDER BY e.date DESC, e.store_id, e.rule_id LIMIT :limit OFFSET :offset"
    ), params).mappings().all()
    return {
        "workspace": ws, "total": total, "limit": limit, "offset": offset,
        "items": [dict(r) for r in items],
    }


def _key(ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str) -> dict[str, Any]:
    return {"ws": ws["workspace_id"], "d": flag_date, "s": store_id, "r": rule_id}


def get_exception(
    conn: Connection, ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str,
) -> dict[str, Any]:
    row = conn.execute(text(
        _ROW_SELECT + " WHERE e.date = :d AND e.store_id = :s AND e.rule_id = :r"
    ), _key(ws, flag_date, store_id, rule_id)).mappings().first()
    if row is None:
        raise TriageError(404, "not_found", "There is no such exception.")
    return dict(row)


def get_detail(
    conn: Connection, ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str,
) -> dict[str, Any]:
    key = _key(ws, flag_date, store_id, rule_id)
    exception = get_exception(conn, ws, flag_date, store_id, rule_id)
    where = "workspace_id = :ws AND flag_date = :d AND store_id = :s AND rule_id = :r"
    notes = conn.execute(text(
        f"SELECT note_id, author_id, body, created_at FROM triage.exception_notes "
        f"WHERE {where} ORDER BY note_id"
    ), key).mappings().all()
    audit = conn.execute(text(
        f"SELECT audit_id, occurred_at, actor_id, action, old_value, new_value "
        f"FROM triage.audit_log WHERE {where} ORDER BY audit_id"
    ), key).mappings().all()
    return {
        "workspace": ws, "exception": exception,
        "notes": [dict(n) for n in notes], "audit": [dict(a) for a in audit],
    }


_WHERE_KEY = "workspace_id = :ws AND flag_date = :d AND store_id = :s AND rule_id = :r"


def _triage_row_exists(conn: Connection, key: dict[str, Any]) -> bool:
    return conn.execute(text(
        f"SELECT EXISTS (SELECT 1 FROM triage.exception_triage WHERE {_WHERE_KEY})"
    ), key).scalar_one()


def acknowledge(
    conn: Connection, ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str,
) -> dict[str, Any]:
    """Record the user's acknowledgement. The first acknowledgement stays,
    so acknowledging again changes nothing."""
    require_analyst(ws)
    key = _key(ws, flag_date, store_id, rule_id)
    with translate():
        updated = conn.execute(text(
            f"UPDATE triage.exception_triage SET acknowledged_by = triage.current_user_id() "
            f"WHERE {_WHERE_KEY} AND acknowledged_by IS NULL"
        ), key).rowcount
        if updated == 0 and not _triage_row_exists(conn, key):
            conn.execute(text(
                "INSERT INTO triage.exception_triage "
                "(workspace_id, flag_date, store_id, rule_id, acknowledged_by) "
                "VALUES (:ws, :d, :s, :r, triage.current_user_id())"
            ), key)
    return get_exception(conn, ws, flag_date, store_id, rule_id)


def change_status(
    conn: Connection, ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str,
    status: str, version: int,
) -> dict[str, Any]:
    """Set the status if nobody changed the flag since ``version`` was
    read; otherwise 409 stale with the state now. Setting the status it
    already has, at the version read, changes nothing (no new version, no
    audit row) and answers the state as it is."""
    require_analyst(ws)
    key = _key(ws, flag_date, store_id, rule_id)
    with translate():
        if version == 0:
            if _triage_row_exists(conn, key):
                changed = 0
            elif status == "open":
                # A flag with no triage row is open already.
                changed = 0
            else:
                conn.execute(text(
                    "INSERT INTO triage.exception_triage "
                    "(workspace_id, flag_date, store_id, rule_id, status) "
                    "VALUES (:ws, :d, :s, :r, :status)"
                ), {**key, "status": status})
                changed = 1
        else:
            changed = conn.execute(text(
                f"UPDATE triage.exception_triage SET status = :status "
                f"WHERE {_WHERE_KEY} AND version = :version"
            ), {**key, "status": status, "version": version}).rowcount
    current = get_exception(conn, ws, flag_date, store_id, rule_id)
    if changed == 0:
        if current["version"] == version and current["status"] == status:
            # The database skips an update that changes nothing.
            return current
        raise TriageError(409, "stale", "Someone else changed this exception first.",
                          current=current)
    return current


def add_note(
    conn: Connection, ws: dict[str, Any], flag_date: date, store_id: int, rule_id: str,
    body: str,
) -> dict[str, Any]:
    require_analyst(ws)
    key = _key(ws, flag_date, store_id, rule_id)
    with translate():
        if not _triage_row_exists(conn, key):
            conn.execute(text(
                "INSERT INTO triage.exception_triage (workspace_id, flag_date, store_id, rule_id) "
                "VALUES (:ws, :d, :s, :r)"
            ), key)
        note = conn.execute(text(
            "INSERT INTO triage.exception_notes (workspace_id, flag_date, store_id, rule_id, body) "
            "VALUES (:ws, :d, :s, :r, :body) "
            "RETURNING note_id, author_id, body, created_at"
        ), {**key, "body": body}).mappings().one()
    return {"note": dict(note), "exception": get_exception(conn, ws, flag_date, store_id, rule_id)}


def orphans(conn: Connection, ws: dict[str, Any]) -> dict[str, Any]:
    rows = conn.execute(text(
        "SELECT flag_date, store_id, rule_id, status, updated_at "
        "FROM triage.orphaned_triage() WHERE workspace_id = :ws"
    ), {"ws": ws["workspace_id"]}).mappings().all()
    return {"workspace": ws, "items": [dict(r) for r in rows]}


def demo_capacity(conn: Connection) -> dict[str, Any]:
    seats = int(conn.execute(text("SELECT triage.demo_seats_left()")).scalar_one())
    return {"available": seats > 0, "seats_left": seats}


def start_demo(conn: Connection) -> dict[str, Any]:
    with translate():
        conn.execute(text("SELECT triage.start_demo('analyst')"))
    return {"workspace": workspace(conn)}
