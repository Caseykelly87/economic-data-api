"""Connection details never reach a response or a log line.

With DATABASE_URL pointing at a server that refuses connections, every
endpoint is called once and every log event is captured. The host and
the password from the URL must appear in none of them.
"""
from collections.abc import Iterator

import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source, response_cache

HOST = "10.255.255.1"
PASSWORD = "s3cr3t-pw"
URL = f"postgresql://reader:{PASSWORD}@{HOST}:1/econ_test?sslmode=require"

PATHS = [
    "/health", "/freshness", "/store-metrics", "/anomalies", "/department-metrics",
    "/dim-stores", "/dashboard-summary?start_date=2025-01-01&end_date=2025-01-31",
    "/summary/dashboard", "/summary/stores", "/summary/stores/1", "/summary/departments",
    "/summary/departments/1", "/summary/exceptions", "/insights/detection-quality",
    "/series", "/metrics/inflation", "/insights/summary",
]


@pytest.fixture
def broken_database(monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(URL))
    monkeypatch.setattr(settings, "DB_CONNECT_TIMEOUT", 1)
    session_module.get_engine.cache_clear()
    session_module.get_sessionmaker.cache_clear()
    grocery_source.reset()
    response_cache.clear()
    app.dependency_overrides.clear()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    session_module.get_engine.cache_clear()
    session_module.get_sessionmaker.cache_clear()
    grocery_source.reset()


def test_no_endpoint_or_log_line_reveals_the_database(broken_database):
    responses = []
    with structlog.testing.capture_logs() as logs:
        for path in PATHS:
            # Retry the database on every request so each path meets it.
            grocery_source.reset()
            responses.append((path, broken_database.get(path)))
    for path, resp in responses:
        assert resp.status_code in (200, 503), path
        assert HOST not in resp.text and PASSWORD not in resp.text, path
    text = repr(logs)
    assert HOST not in text
    assert PASSWORD not in text


def test_macro_endpoints_answer_503_when_the_database_is_down(broken_database):
    resp = broken_database.get("/series")
    assert resp.status_code == 503
    assert resp.json() == {"detail": "The database is not available."}
