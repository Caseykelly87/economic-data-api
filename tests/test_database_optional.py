"""The grocery side must run without any database settings.

With no DB_HOST/DB_NAME/DB_USER the app starts, the grocery endpoints
serve data, the macro endpoints answer 503 with a reason, and /health
reports the macro pipeline as not configured rather than degraded.
"""
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, settings
from app.db import session as session_module
from app.main import app

DB_FIELDS = ("DATABASE_URL", "DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")


@contextmanager
def _no_database():
    with patch.multiple(settings, **{name: None for name in DB_FIELDS}):
        yield


@pytest.fixture
def bare_client():
    """A client with no dependency overrides, so get_db runs for real."""
    app.dependency_overrides.clear()
    with _no_database(), TestClient(app) as c:
        yield c


def test_settings_construct_without_database_variables(monkeypatch):
    for name in DB_FIELDS:
        monkeypatch.delenv(name, raising=False)
    built = Settings(_env_file=None)
    assert built.database_configured is False


def test_settings_report_configured_when_host_name_and_user_are_set():
    built = Settings(_env_file=None, DB_HOST="db", DB_NAME="econ", DB_USER="reader")
    assert built.database_configured is True


def test_database_url_escapes_special_characters_in_password():
    built = Settings(
        _env_file=None, DB_HOST="db", DB_NAME="econ", DB_USER="reader", DB_PASSWORD="p@ss:w/rd"
    )
    url = built.database_url
    assert url.password == "p@ss:w/rd"
    assert url.host == "db" and url.database == "econ"


@pytest.mark.parametrize(
    "path", ["/series", "/series/CPIAUCSL", "/metrics/inflation", "/insights/summary"]
)
def test_macro_endpoints_return_503_with_reason_when_not_configured(bare_client, path):
    resp = bare_client.get(path)
    assert resp.status_code == 503
    assert "not configured" in resp.json()["detail"]
    assert "DB_HOST" in resp.json()["detail"]


def test_grocery_endpoints_serve_data_without_database(bare_client):
    resp = bare_client.get("/store-metrics", params={"limit": 1})
    assert resp.status_code == 200
    assert resp.json()["total"] > 0


def test_health_reports_macro_not_configured_and_stays_healthy(bare_client):
    resp = bare_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["macro_pipeline"]["status"] == "not_configured"
    assert "DB_HOST" in body["macro_pipeline"]["reason"]
    assert body["macro_pipeline"]["last_refresh"] is None


def test_engine_sets_a_connect_timeout():
    """A black-holed database host must not hold a request or a health
    probe for the operating system's TCP timeout."""
    session_module.get_engine.cache_clear()
    try:
        with patch.multiple(settings, DB_HOST="db", DB_NAME="econ", DB_USER="reader"), \
             patch.object(session_module, "create_engine") as mock_create:
            session_module.get_engine()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["connect_args"]["connect_timeout"] == settings.DB_CONNECT_TIMEOUT
        assert settings.DB_CONNECT_TIMEOUT > 0
    finally:
        session_module.get_engine.cache_clear()


def test_engine_tests_connections_and_keeps_the_pool_small():
    """A pooled serverless database closes idle connections and limits
    how many one client may hold."""
    session_module.get_engine.cache_clear()
    try:
        with patch.multiple(settings, DB_HOST="db", DB_NAME="econ", DB_USER="reader"), \
             patch.object(session_module, "create_engine") as mock_create:
            session_module.get_engine()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["pool_pre_ping"] is True
        assert kwargs["pool_size"] == settings.DB_POOL_SIZE
        assert kwargs["max_overflow"] == settings.DB_MAX_OVERFLOW
        assert kwargs["pool_recycle"] == settings.DB_POOL_RECYCLE_SECONDS
        assert kwargs["pool_timeout"] == settings.DB_POOL_TIMEOUT
    finally:
        session_module.get_engine.cache_clear()
