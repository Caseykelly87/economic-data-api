"""Load on a real Postgres: a statement held up past the role's
statement_timeout, and a pool with no free connection, both answer 503
with Retry-After and leave database mode on."""
import threading
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source, response_cache

ROLE = "api_slow_reader_test"


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


@pytest.fixture
def slow_role(grocery_engine, monkeypatch):
    """A read-only role with a 300 ms statement_timeout, the setting
    docs/deploy.md asks for on the API's role (at a test-sized value)."""
    # The role logs in with the test database's own password: a server that
    # asks for one over TCP (the CI service container) refuses a role without.
    password = grocery_engine.url.password
    quoted = (password or "").replace("'", "''")
    password_clause = f" PASSWORD '{quoted}'" if password else ""
    with grocery_engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {ROLE}"))
        conn.execute(text(f"CREATE ROLE {ROLE} LOGIN{password_clause}"))
        conn.execute(text(f"ALTER ROLE {ROLE} SET statement_timeout = '300ms'"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA grocery, ops TO {ROLE}"))
        conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops TO {ROLE}"))
    url = grocery_engine.url.set(username=ROLE)
    monkeypatch.setattr(
        settings, "DATABASE_URL", SecretStr(url.render_as_string(hide_password=False))
    )
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    yield
    session_module.get_engine().dispose()
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    with grocery_engine.begin() as conn:
        conn.execute(text(f"DROP OWNED BY {ROLE}"))
        conn.execute(text(f"DROP ROLE {ROLE}"))


def test_a_statement_past_the_timeout_is_503_not_fixtures(client, grocery_engine, slow_role):
    locked = threading.Event()
    release = threading.Event()

    def hold_lock():
        with grocery_engine.begin() as conn:
            conn.execute(text("LOCK TABLE grocery.anomaly_flags IN ACCESS EXCLUSIVE MODE"))
            locked.set()
            release.wait(10)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    try:
        assert locked.wait(5)
        resp = client.get("/summary/exceptions")
    finally:
        release.set()
        holder.join()
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "5"
    state = grocery_source.resolve_state()
    assert state.source == "database"
    assert client.get("/summary/exceptions").json()["freshness"]["source"] == "database"


def test_an_exhausted_pool_is_503_not_fixtures(client, use_database, monkeypatch):
    monkeypatch.setattr(settings, "DB_POOL_SIZE", 1)
    monkeypatch.setattr(settings, "DB_MAX_OVERFLOW", 0)
    monkeypatch.setattr(settings, "DB_POOL_TIMEOUT", 1)
    session_module.get_engine.cache_clear()
    held = session_module.get_engine().connect()
    try:
        resp = client.get("/summary/stores")
    finally:
        held.close()
    assert resp.status_code == 503
    assert "Retry-After" in resp.headers
    assert client.get("/summary/stores").json()["freshness"]["source"] == "database"
