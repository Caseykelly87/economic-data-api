"""A DATABASE_URL that cannot be parsed counts as not configured: the
grocery endpoints serve the bundled files, /health answers, and the
warning says what is wrong without repeating the value."""
from collections.abc import Iterator

import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings, settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source

BAD = [
    "postgresql+asyncpg://reader:pw-secret@db.example/econ",
    "postgresql://reader:pw-secret@db.example:notaport/econ",
    "not a url at all pw-secret",
]


@pytest.mark.parametrize("raw", BAD)
def test_settings_treat_a_bad_url_as_not_configured(raw):
    built = Settings(_env_file=None, DATABASE_URL=raw)
    assert built.grocery_database_configured is False
    assert built.database_configured is False
    assert "DATABASE_URL" in built.database_not_configured_reason
    assert "pw-secret" not in built.database_not_configured_reason


def test_db_fields_still_work_beside_a_bad_url():
    built = Settings(_env_file=None, DATABASE_URL=BAD[0], DB_HOST="h", DB_NAME="n", DB_USER="u")
    assert built.database_configured is True
    assert built.database_url.host == "h"


@pytest.fixture(params=BAD)
def bad_url_client(request, monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(request.param))
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c
    session_module.get_engine.cache_clear()
    grocery_source.reset()


def test_every_grocery_endpoint_and_health_keep_working(bad_url_client):
    with structlog.testing.capture_logs() as logs:
        health = bad_url_client.get("/health")
        rows = bad_url_client.get("/store-metrics", params={"limit": 1})
        summary = bad_url_client.get("/summary/stores")
        macro = bad_url_client.get("/series")
    assert health.status_code == 200
    assert health.json()["grocery_pipeline"]["reason"] == "not_configured"
    assert rows.status_code == 200 and rows.json()["total"] == 16081
    assert summary.json()["freshness"]["source"] == "fixture"
    assert macro.status_code == 503
    assert any(e["event"] == "database_url_invalid" for e in logs)
    assert "pw-secret" not in repr(logs) + health.text + macro.text
