"""Mart and landing answers agree on a database the ETL really built.

Opt in: set ETL_MARTS_DATABASE_URL to a database where economic-data-etl
migrated, loaded data (load-canonical, run-daily, backfill) and ran its
dbt build. The test only reads it. Every request the portal makes is
compared, with store and department ids read from the API's own
answers; on the frozen window the bundled files are compared as well.
This is the check for windows past the frozen one (the daily
rehearsal), where the captured marts in tests/fixtures/marts do not
reach, and for a chain other than the bundled one: set ETL_FILES_DIR to
a folder of that chain's files (for the reference chain, the ETL's
data/processed/canonical) and the frozen-window comparison reads them
instead of the bundled files.
"""
import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import GROCERY_FILES, settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source, mart_summaries, response_cache

URL = os.environ.get("ETL_MARTS_DATABASE_URL")
FILES_DIR = os.environ.get("ETL_FILES_DIR")
FROZEN = {"start": "2024-01-01", "end": "2025-12-31"}

pytestmark = pytest.mark.skipif(
    not URL, reason="ETL_MARTS_DATABASE_URL is not set; needs a database built by the ETL"
)


def _reset() -> None:
    if session_module.get_engine.cache_info().currsize:
        session_module.get_engine().dispose()
    session_module.get_engine.cache_clear()
    session_module.get_sessionmaker.cache_clear()
    grocery_source.reset()
    response_cache.clear()


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with pytest.MonkeyPatch.context() as m:
        m.setattr(settings, "DATABASE_URL", SecretStr(URL or ""))
        _reset()
        app.dependency_overrides.clear()
        with TestClient(app) as c:
            yield c
        _reset()


def _get(client: TestClient, path: str) -> dict:
    resp = client.get(path)
    assert resp.status_code == 200, (path, resp.text)
    return resp.json()


def _figures(body: dict) -> dict:
    return {k: v for k, v in body.items() if k not in ("freshness", "served_from")}


def _unavailable(*_args, **_kwargs):
    raise mart_summaries.MartUnavailable("any", "forced by the test")


def _paths(client: TestClient) -> list[str]:
    stores = [s["store_id"] for s in _get(client, "/summary/stores")["stores"]]
    departments = [d["department_id"] for d in _get(client, "/summary/departments")["departments"]]
    return [
        "/summary/dashboard",
        "/summary/stores",
        *[f"/summary/stores/{s}" for s in stores],
        "/summary/departments",
        *[f"/summary/departments/{d}" for d in departments],
        "/summary/exceptions",
    ]


def test_every_portal_request_is_the_same_from_the_mart_and_the_landing_tables(client):
    health = _get(client, "/health")["grocery_pipeline"]
    assert health["served_from"] == "mart", health["marts"]
    differing = []
    paths = _paths(client)
    for path in paths:
        response_cache.clear()
        mart = _get(client, path)
        assert mart["served_from"] == "mart", path
        with pytest.MonkeyPatch.context() as m:
            m.setattr(mart_summaries, "_read", _unavailable)
            response_cache.clear()
            landing = _get(client, path)
        assert landing["served_from"] == "landing"
        if _figures(mart) != _figures(landing):
            differing.append(path)
    assert differing == [], f"{len(differing)} of {len(paths)} differ"


def test_on_the_frozen_window_the_files_agree_too(client):
    window = _get(client, "/summary/dashboard")["window"]
    if window != FROZEN:
        pytest.skip(f"the database holds {window}, not the frozen window")
    paths = _paths(client)
    mart = {p: _figures(_get(client, p)) for p in paths}
    with pytest.MonkeyPatch.context() as m:
        m.setattr(settings, "DATABASE_URL", None)
        if FILES_DIR:
            for name in ("store_daily_metrics", "department_daily_metrics", "anomaly_flags",
                         "dim_stores"):
                spec = GROCERY_FILES[name]
                m.setattr(settings, spec.setting, os.path.join(FILES_DIR, spec.filename))
        _reset()
        files = {p: _figures(_get(client, p)) for p in paths}
    _reset()
    assert [p for p in paths if mart[p] != files[p]] == []
