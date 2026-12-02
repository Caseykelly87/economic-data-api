"""Choosing the grocery data source without a reachable database.

Database mode needs DATABASE_URL and rows in the landing tables. These
tests cover the cases that fall back to the bundled files: no URL, and a
URL whose server does not answer. The database-backed cases are in
tests/integration/test_grocery_database_states.py.
"""
from collections.abc import Iterator
from datetime import date
from unittest.mock import patch

import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source

# Nothing listens on port 1, so the connection is refused at once.
UNREACHABLE = "postgresql://reader:hunter2@127.0.0.1:1/econ_test"


@pytest.fixture
def unreachable(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(UNREACHABLE))
    monkeypatch.setattr(settings, "DB_CONNECT_TIMEOUT", 1)
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    yield
    session_module.get_engine.cache_clear()
    grocery_source.reset()


@pytest.fixture
def bare_client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c


def test_no_url_serves_fixtures_and_says_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_URL", None)
    state = grocery_source.resolve_state()
    assert state.source == "fixture"
    assert state.reason == "not_configured"
    assert state.data_through == date(2025, 12, 31)
    assert state.last_run is None


def test_unreachable_database_serves_fixtures_and_says_so(unreachable):
    state = grocery_source.resolve_state()
    assert state.source == "fixture"
    assert state.reason == "unreachable"


def test_after_a_failure_the_database_is_not_retried_at_once(unreachable):
    grocery_source.resolve_state()
    with patch.object(grocery_source, "_database_state") as probe:
        state = grocery_source.resolve_state()
    probe.assert_not_called()
    assert state.reason == "unreachable"


def test_retry_happens_once_the_wait_is_over(unreachable, monkeypatch):
    monkeypatch.setattr(settings, "DB_RETRY_AFTER_SECONDS", 0)
    grocery_source.resolve_state()
    with patch.object(grocery_source, "_database_state", return_value=None) as probe:
        state = grocery_source.resolve_state()
    probe.assert_called_once()
    assert state.reason == "empty"


def test_rows_are_served_from_fixtures_while_the_database_is_down(unreachable, bare_client):
    resp = bare_client.get("/store-metrics", params={"limit": 1})
    assert resp.status_code == 200
    assert resp.json()["total"] == 5848


def test_the_failure_log_names_neither_host_nor_password(unreachable):
    with structlog.testing.capture_logs() as logs:
        grocery_source.resolve_state()
    text = repr(logs)
    assert any(entry["event"] == "grocery_database_unavailable" for entry in logs)
    assert "127.0.0.1" not in text
    assert "hunter2" not in text
