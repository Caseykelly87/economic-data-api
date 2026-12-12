"""A real PostgreSQL server that will not serve this role.

Two roles are created for each test and dropped after it: one the server
refuses at connect time (CONNECTION LIMIT 0: "too many connections for
role", which the driver reports with no SQLSTATE), and one that connects
but has no grant on the grocery tables (SQLSTATE 42501). Nothing here
sets an error code by hand.
"""
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.core.config import settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source

FULL_ROLE = "api_refusal_full"
UNGRANTED_ROLE = "api_refusal_ungranted"
PASSWORD = "refusal-test"
INSIDE = {"start_date": "2025-12-01", "end_date": "2025-12-07"}


@pytest.fixture
def roles(grocery_engine: Engine) -> Iterator[Engine]:
    with grocery_engine.begin() as conn:
        for role in (FULL_ROLE, UNGRANTED_ROLE):
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        conn.execute(
            text(f"CREATE ROLE {FULL_ROLE} LOGIN PASSWORD '{PASSWORD}' CONNECTION LIMIT 0")
        )
        conn.execute(text(f"CREATE ROLE {UNGRANTED_ROLE} LOGIN PASSWORD '{PASSWORD}'"))
    yield grocery_engine
    with grocery_engine.begin() as conn:
        for role in (FULL_ROLE, UNGRANTED_ROLE):
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))


def _as_role(engine: Engine, role: str, monkeypatch: pytest.MonkeyPatch) -> None:
    url = engine.url.set(username=role, password=PASSWORD)
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(url.render_as_string(False)))
    session_module.get_engine.cache_clear()
    grocery_source.reset()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c
    if session_module.get_engine.cache_info().currsize:
        session_module.get_engine().dispose()
    session_module.get_engine.cache_clear()
    grocery_source.reset()


def test_a_server_with_no_slot_for_the_role_is_busy(roles, client, monkeypatch):
    _as_role(roles, FULL_ROLE, monkeypatch)
    for params in (INSIDE, {}):
        resp = client.get("/store-metrics", params=params)
        assert resp.status_code == 503
        assert resp.json() == {
            "detail": grocery_source.BUSY_MESSAGE, "reason": "busy", "data_through": "2025-12-31",
        }
        assert resp.headers["Retry-After"] == "5"
    # Busy is not down: the next request asks the database again.
    with grocery_source._lock:
        assert grocery_source._retry_after == 0.0
    assert PASSWORD not in resp.text


def test_a_database_that_answers_with_an_error_serves_only_what_the_files_hold(
    roles, client, monkeypatch
):
    _as_role(roles, UNGRANTED_ROLE, monkeypatch)
    past = client.get("/dashboard-summary", params={"start_date": "2026-12-01",
                                                    "end_date": "2026-12-07"})
    assert past.status_code == 503
    assert (past.json()["reason"], past.json()["data_through"]) == ("error", "2025-12-31")
    assert 1 <= int(past.headers["Retry-After"]) <= settings.DB_RETRY_AFTER_SECONDS
    covered = client.get("/dashboard-summary", params=INSIDE)
    assert covered.status_code == 200
    assert (covered.json()["served_from"], covered.json()["data_through"]) == (
        "fixture", "2025-12-31",
    )
    health = client.get("/health").json()["grocery_pipeline"]
    assert (health["reason"], health["stale"]) == ("error", True)
