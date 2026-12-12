"""A configured database that is not serving never reads as zero.

The bundled files end on 2025-12-31. While DATABASE_URL is set but the
database cannot serve, a request the files cover is answered from them
and says so (served_from "fixture", data_through); a request that
reaches past them (or has no upper bound) is a 503 that says why and
how far the files go. Without a database configured the files are the
data and answer everything, still saying how far they go.

The database here is a real refused connection: a port nothing listens
on. A busy database is in test_database_busy.py.
"""
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.db import session as session_module
from app.main import app
from app.services import grocery_source

FILES_END = "2025-12-31"
LAST_WEEK = {"start_date": "2026-12-01", "end_date": "2026-12-07"}
INSIDE = {"start_date": "2025-12-01", "end_date": "2025-12-07"}

RANGED = ["/store-metrics", "/department-metrics", "/anomalies", "/dashboard-summary",
          "/summary/exceptions"]
UNBOUNDED = [
    ("/store-metrics", {}),
    ("/store-metrics", {"start_date": "2025-12-01"}),
    ("/department-metrics", {}),
    ("/anomalies", {}),
    ("/dim-stores", {}),
    ("/summary/dashboard", {}),
    ("/summary/stores", {}),
    ("/summary/stores/1", {}),
    ("/summary/departments", {}),
    ("/summary/departments/1", {}),
    ("/summary/exceptions", {}),
]


def _use_url(monkeypatch: pytest.MonkeyPatch, url: str | None) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", None if url is None else SecretStr(url))
    monkeypatch.setattr(settings, "DB_CONNECT_TIMEOUT", 2)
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


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nothing listens on port 1, so the connection is refused at once.
    _use_url(monkeypatch, "postgresql://reader:hunter2@127.0.0.1:1/econ_test")


def _assert_not_serving(resp, reason: str) -> None:
    assert resp.status_code == 503, resp.text
    body = resp.json()
    assert set(body) == {"detail", "reason", "data_through"}
    assert (body["reason"], body["data_through"]) == (reason, FILES_END)
    assert 1 <= int(resp.headers["Retry-After"]) <= 30
    assert "hunter2" not in resp.text and "127.0.0.1" not in resp.text


# --- a refused connection ----------------------------------------------------

@pytest.mark.parametrize("path", RANGED)
def test_a_range_past_the_files_is_503_not_zero(refused, client, path):
    _assert_not_serving(client.get(path, params=LAST_WEEK), "unreachable")


@pytest.mark.parametrize(("path", "params"), UNBOUNDED)
def test_a_request_with_no_upper_bound_reaches_the_present(refused, client, path, params):
    _assert_not_serving(client.get(path, params=params), "unreachable")


@pytest.mark.parametrize("path", RANGED)
def test_a_range_the_files_cover_is_answered_from_them_and_says_so(refused, client, path):
    resp = client.get(path, params=INSIDE)
    assert resp.status_code == 200
    body = resp.json()
    assert (body["served_from"], body["data_through"]) == ("fixture", FILES_END)


def test_files_answering_for_the_database_are_flagged_stale(refused, client):
    body = client.get("/summary/exceptions", params=INSIDE).json()
    assert body["freshness"]["stale"] is True
    assert body["freshness"]["reason"] == "unreachable"
    fresh = client.get("/freshness").json()
    assert (fresh["stale"], fresh["reason"], fresh["data_through"]) == (
        True, "unreachable", FILES_END,
    )


def test_the_covered_answer_has_the_same_figures_as_without_a_database(
    refused, client, monkeypatch
):
    during = client.get("/dashboard-summary", params=INSIDE).json()
    _use_url(monkeypatch, None)
    offline = client.get("/dashboard-summary", params=INSIDE).json()
    assert during == offline
    assert during["total_sales"] > 0


def test_the_last_day_of_the_files_is_covered(refused, client):
    resp = client.get("/store-metrics", params={"start_date": FILES_END, "end_date": FILES_END})
    assert resp.status_code == 200
    assert resp.json()["total"] > 0
    after = client.get("/store-metrics", params={"end_date": "2026-01-01"})
    _assert_not_serving(after, "unreachable")


def test_validation_still_comes_first(refused, client):
    assert client.get("/store-metrics", params={"limit": 0}).status_code == 422
    inverted = {"start_date": "2026-12-07", "end_date": "2026-12-01"}
    assert client.get("/store-metrics", params=inverted).status_code == 400


# --- no database configured: the files are the data -----------------------

def test_without_a_database_the_files_answer_every_range_and_say_where_they_end(
    client, monkeypatch
):
    _use_url(monkeypatch, None)
    body = client.get("/dashboard-summary", params=LAST_WEEK).json()
    assert body["total_sales"] == 0.0
    assert (body["served_from"], body["data_through"]) == ("fixture", FILES_END)
    resp = client.get("/dim-stores")
    assert resp.status_code == 200
    assert (resp.headers["X-Served-From"], resp.headers["X-Data-Through"]) == (
        "fixture", FILES_END,
    )
    summary = client.get("/summary/dashboard").json()
    assert (summary["served_from"], summary["data_through"]) == ("fixture", FILES_END)
    assert summary["freshness"]["stale"] is False


def test_a_browser_on_another_origin_may_read_the_source_headers(client, monkeypatch):
    _use_url(monkeypatch, None)
    resp = client.get("/dim-stores", headers={"Origin": "https://portal.example"})
    exposed = resp.headers["Access-Control-Expose-Headers"].lower()
    assert "x-served-from" in exposed and "x-data-through" in exposed
