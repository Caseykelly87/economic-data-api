"""The triage routes against a real PostgreSQL with the ETL's triage schema.

The schema comes from tests/contracts/triage_schema.sql (the ETL's
revision 0008). The routes connect as ``ks_app`` with a password, as in
production, so row-level security, the column grants and the triggers
run for real; marts.exception_list and marts.dim_store hold the captured
marts of the bundled files.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.api.routes import triage as routes
from app.core import auth
from app.core.config import settings
from app.db import triage_session
from app.main import app
from app.services import triage as svc
from tests import triage_tokens as tokens

SCHEMA_SQL = Path(__file__).resolve().parents[1] / "contracts" / "triage_schema.sql"
APP_PASSWORD = "ks_app_test_pw"
ANALYST, VIEWER, VISITOR = "user_analyst", "user_viewer", "user_visitor"


def _ensure_role(conn, name: str, login: bool) -> None:
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name}).first()
    if exists is None:
        try:
            conn.execute(text(f"CREATE ROLE {name} NOLOGIN NOBYPASSRLS"))
        except Exception:  # another session created it first
            pass
    if login:
        conn.execute(text(f"ALTER ROLE {name} LOGIN PASSWORD '{APP_PASSWORD}'"))


@pytest.fixture(scope="module")
def triage_db(grocery_engine: Engine) -> Iterator[Engine]:
    with grocery_engine.begin() as conn:
        _ensure_role(conn, "ks_reader", login=False)
        _ensure_role(conn, "ks_app", login=True)
        conn.execute(text("DROP SCHEMA IF EXISTS triage CASCADE"))
    with grocery_engine.begin() as conn:
        conn.execute(text("GRANT USAGE ON SCHEMA marts, grocery TO ks_reader"))
        conn.execute(text("GRANT SELECT ON ALL TABLES IN SCHEMA marts TO ks_reader"))
        # The raw cursor, so the driver does not read "%" in the SQL as a
        # parameter marker.
        with conn.connection.cursor() as cursor:
            cursor.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
    yield grocery_engine
    with grocery_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS triage CASCADE"))


@pytest.fixture
def client(triage_db: Engine, monkeypatch) -> Iterator[TestClient]:
    url = triage_db.url.set(username="ks_app", password=APP_PASSWORD)
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", True)
    monkeypatch.setattr(settings, "TRIAGE_DATABASE_URL",
                        SecretStr(url.render_as_string(hide_password=False)))
    monkeypatch.setattr(settings, "CLERK_ISSUER", tokens.ISSUER)
    monkeypatch.setattr(settings, "CLERK_AUTHORIZED_PARTIES", tokens.PORTAL)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", tokens.public_pem())
    # One connection, so every request reuses it after the one before.
    monkeypatch.setattr(settings, "TRIAGE_POOL_SIZE", 1)
    monkeypatch.setattr(settings, "TRIAGE_MAX_OVERFLOW", 0)
    triage_session.get_triage_engine.cache_clear()
    auth._pem_key.cache_clear()
    with triage_db.begin() as conn:
        conn.execute(text(
            "TRUNCATE triage.audit_log, triage.exception_notes, triage.exception_triage, "
            "triage.members"
        ))
        conn.execute(text("DELETE FROM triage.workspaces WHERE kind = 'demo'"))
        conn.execute(text(
            "INSERT INTO triage.members (workspace_id, user_id, role) "
            "SELECT workspace_id, u.user_id, u.role FROM triage.workspaces, "
            "(VALUES (:a, 'analyst'), (:v, 'viewer')) AS u (user_id, role) WHERE kind = 'main'"
        ), {"a": ANALYST, "v": VIEWER})
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    triage_session.get_triage_engine().dispose()
    triage_session.get_triage_engine.cache_clear()


@pytest.fixture(scope="module")
def flags(triage_db: Engine) -> list[tuple[str, int, str]]:
    with triage_db.connect() as conn:
        rows = conn.execute(text(
            "SELECT date, store_id, rule_id FROM marts.exception_list "
            "ORDER BY date DESC, store_id, rule_id LIMIT 3"
        )).all()
    return [(r.date.isoformat(), r.store_id, r.rule_id) for r in rows]


def _as(user: str, request_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {tokens.mint(user)}"}
    if request_id:
        headers["X-Request-ID"] = request_id
    return headers


def _path(flag, suffix: str = "") -> str:
    d, store, rule = flag
    return f"/triage/exceptions/{d}/{store}/{rule}{suffix}"


def test_me_lists_the_workspace_and_role(client):
    body = client.get("/triage/me", headers=_as(ANALYST)).json()
    assert body["user_id"] == ANALYST
    assert [(w["kind"], w["role"], w["expires_at"]) for w in body["workspaces"]] == [
        ("main", "analyst", None)
    ]


def test_the_list_is_the_mart_with_triage_state(client, triage_db, flags):
    with triage_db.connect() as conn:
        total = conn.execute(text("SELECT count(*) FROM marts.exception_list")).scalar_one()
    body = client.get("/triage/exceptions?limit=5", headers=_as(VIEWER)).json()
    assert body["total"] == total
    first = body["items"][0]
    assert (first["date"], first["store_id"], first["rule_id"]) == flags[0]
    assert (first["status"], first["version"], first["note_count"]) == ("open", 0, 0)
    assert first["store_name"]


def test_acknowledge_is_recorded_once(client, flags):
    first = client.post(_path(flags[0], "/acknowledge"), headers=_as(ANALYST))
    assert first.status_code == 200
    exc = first.json()["exception"]
    assert (exc["acknowledged_by"], exc["version"]) == (ANALYST, 1)
    again = client.post(_path(flags[0], "/acknowledge"), headers=_as(ANALYST)).json()["exception"]
    assert (again["acknowledged_at"], again["version"]) == (exc["acknowledged_at"], 1)


def test_a_status_change_needs_the_version_it_read(client, flags):
    path = _path(flags[1], "/status")
    made = client.put(path, headers=_as(ANALYST), json={"status": "investigating", "version": 0})
    assert made.status_code == 200
    assert made.json()["exception"]["version"] == 1
    stale = client.put(path, headers=_as(ANALYST), json={"status": "resolved", "version": 0})
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale"
    assert stale.json()["current"]["status"] == "investigating"
    done = client.put(path, headers=_as(ANALYST), json={"status": "resolved", "version": 1})
    assert done.json()["exception"]["status"] == "resolved"
    filtered = client.get("/triage/exceptions?status=resolved", headers=_as(VIEWER)).json()
    assert [(i["date"], i["store_id"], i["rule_id"]) for i in filtered["items"]] == [flags[1]]


def test_notes_and_the_audit_trail_with_the_request_id(client, flags):
    request_id = str(uuid.uuid4())
    made = client.post(_path(flags[2], "/notes"), headers=_as(ANALYST, request_id),
                       json={"body": "Checked with the store manager."})
    assert made.status_code == 201
    assert made.json()["note"]["author_id"] == ANALYST
    assert made.json()["exception"]["note_count"] == 1
    detail = client.get(_path(flags[2]), headers=_as(VIEWER)).json()
    assert [n["body"] for n in detail["notes"]] == ["Checked with the store manager."]
    assert [a["action"] for a in detail["audit"]] == ["created", "note_added"]
    assert {a["actor_id"] for a in detail["audit"]} == {ANALYST}


def test_a_note_must_be_1_to_1000_characters(client, flags):
    for body in ("", "x" * 1001):
        resp = client.post(_path(flags[0], "/notes"), headers=_as(ANALYST), json={"body": body})
        assert resp.status_code == 422


def test_a_viewer_reads_but_cannot_change(client, flags):
    assert client.get(_path(flags[0]), headers=_as(VIEWER)).status_code == 200
    for method, suffix, body in [
        ("POST", "/acknowledge", None),
        ("PUT", "/status", {"status": "resolved", "version": 0}),
        ("POST", "/notes", {"body": "no"}),
    ]:
        resp = client.request(method, _path(flags[0], suffix), headers=_as(VIEWER), json=body)
        assert resp.status_code == 403, suffix
        assert resp.json()["code"] == "forbidden"


def test_the_database_refuses_a_viewer_even_if_the_api_check_is_skipped(
    client, flags, monkeypatch,
):
    monkeypatch.setattr(svc, "require_analyst", lambda ws: None)
    resp = client.put(_path(flags[0], "/status"), headers=_as(VIEWER),
                      json={"status": "resolved", "version": 0})
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"


def test_an_unknown_flag_is_404(client):
    path = "/triage/exceptions/2001-01-01/1/sales_low"
    assert client.get(path, headers=_as(VIEWER)).json()["code"] == "not_found"
    assert client.post(path + "/acknowledge", headers=_as(ANALYST)).status_code == 404


def test_a_visitor_starts_a_demo_and_sees_only_it(client, flags):
    assert client.get("/triage/exceptions", headers=_as(VISITOR)).json()["code"] == "no_workspace"
    started = client.post("/triage/demo", headers=_as(VISITOR))
    assert started.status_code == 200
    ws = started.json()["workspace"]
    assert (ws["kind"], ws["role"]) == ("demo", "analyst")
    assert client.post("/triage/demo", headers=_as(VISITOR)).json() == started.json()
    page = client.get("/triage/exceptions?limit=200", headers=_as(VISITOR)).json()
    seeded = [i for i in page["items"] if i["version"] > 0]
    assert len(seeded) == 5
    assert sum(i["note_count"] for i in seeded) == 2
    client.put(_path(flags[0], "/status"), headers=_as(ANALYST),
               json={"status": "resolved", "version": 0})
    mine = client.get(_path(flags[0]), headers=_as(VISITOR)).json()["exception"]
    assert mine["updated_by"] in (None, VISITOR)


def test_a_member_of_the_main_workspace_cannot_start_a_demo(client):
    resp = client.post("/triage/demo", headers=_as(ANALYST))
    assert resp.status_code == 409
    assert resp.json()["code"] == "already_member"


def test_orphans_list_triage_rows_whose_flag_left_the_mart(client, triage_db, flags):
    client.put(_path(flags[0], "/status"), headers=_as(ANALYST),
               json={"status": "investigating", "version": 0})
    d, store, rule = flags[0]
    key = {"d": d, "s": store, "r": rule}
    with triage_db.begin() as conn:
        saved = conn.execute(text(
            "SELECT * FROM marts.exception_list WHERE date = :d AND store_id = :s AND rule_id = :r"
        ), key).mappings().one()
        conn.execute(text(
            "DELETE FROM marts.exception_list WHERE date = :d AND store_id = :s AND rule_id = :r"
        ), key)
    try:
        body = client.get("/triage/orphans", headers=_as(VIEWER)).json()
        assert [(i["flag_date"], i["store_id"], i["rule_id"], i["status"]) for i in body["items"]] \
            == [(d, store, rule, "investigating")]
        assert client.get("/triage/orphans", headers=_as(VISITOR)).json()["code"] == "no_workspace"
    finally:
        with triage_db.begin() as conn:
            columns = ", ".join(saved.keys())
            values = ", ".join(f":{c}" for c in saved.keys())
            conn.execute(text(f"INSERT INTO marts.exception_list ({columns}) VALUES ({values})"),
                         dict(saved))


def test_one_users_identity_never_carries_into_the_next_request(client):
    """The pool holds one connection here, so the second request reuses
    the first one's connection; the user setting ended with its
    transaction."""
    assert client.get("/triage/me", headers=_as(ANALYST)).json()["workspaces"]
    assert client.get("/triage/me", headers=_as(VISITOR)).json()["workspaces"] == []


def test_triage_is_404_when_switched_off(client, monkeypatch):
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", False)
    assert client.get("/triage/me", headers=_as(ANALYST)).status_code == 404


def test_public_routes_are_unchanged_by_triage(client):
    """The public summaries keep their own pool and role and send no
    cookie; triage adds nothing to their responses."""
    resp = client.get("/summary/exceptions?limit=1")
    assert "set-cookie" not in resp.headers
    assert routes.router.prefix == "/triage"


def test_setting_the_status_it_already_has_changes_nothing(client, flags):
    path = _path(flags[2], "/status")
    unchanged = client.put(path, headers=_as(ANALYST), json={"status": "open", "version": 0})
    assert unchanged.status_code == 200
    assert unchanged.json()["exception"]["version"] == 0
    made = client.put(path, headers=_as(ANALYST), json={"status": "investigating", "version": 0})
    assert made.json()["exception"]["version"] == 1
    again = client.put(path, headers=_as(ANALYST), json={"status": "investigating", "version": 1})
    assert again.status_code == 200
    assert again.json()["exception"]["version"] == 1
    audit = client.get(_path(flags[2]), headers=_as(ANALYST)).json()["audit"]
    assert [a["action"] for a in audit] == ["created"]


def test_demo_capacity_counts_live_demos_with_no_user(client):
    from app.services import response_cache

    response_cache.clear()
    assert client.get("/triage/demo/capacity").json() == {"available": True, "seats_left": 50}
    client.post("/triage/demo", headers=_as(VISITOR))
    response_cache.clear()
    assert client.get("/triage/demo/capacity").json()["seats_left"] == 49
    response_cache.clear()


def test_the_pool_refuses_a_role_that_could_step_around_the_policies(client, triage_db):
    with triage_db.connect() as conn:
        superuser = conn.execute(text(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        )).scalar()
        problem = triage_session.role_problem(conn)
    if superuser:
        assert problem is not None and "superuser" in problem
    with triage_session.get_triage_engine().connect() as conn:
        assert triage_session.role_problem(conn) is None


def test_the_pool_answers_503_while_its_role_is_unsafe(client, monkeypatch):
    triage_session.get_triage_engine().dispose()
    triage_session.get_triage_engine.cache_clear()
    with monkeypatch.context() as patched:
        patched.setattr(triage_session, "role_problem", lambda conn: "Triage is not configured.")
        resp = client.get("/triage/me", headers=_as(ANALYST))
        assert resp.status_code == 503
    assert client.get("/triage/me", headers=_as(ANALYST)).status_code == 200
