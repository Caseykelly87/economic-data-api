"""The summary cache in file mode: a repeat request is served from the
cache, and a rewritten data file is picked up on the next request."""
import os
import shutil

import pandas as pd
import pytest

from app.core.config import settings
from app.services import response_cache

FIXTURE = "app/fixtures/store_daily_metrics.parquet"


@pytest.fixture(autouse=True)
def fresh_cache():
    response_cache.clear()
    yield
    response_cache.clear()


def test_repeat_request_is_a_cache_hit(client):
    first = client.get("/summary/stores").json()
    second = client.get("/summary/stores").json()
    assert response_cache.stats()["hits"] == 1
    assert first["stores"] == second["stores"]


def test_freshness_is_recomputed_on_a_hit(client):
    first = client.get("/summary/stores").json()["freshness"]["as_of"]
    second = client.get("/summary/stores").json()["freshness"]["as_of"]
    assert second >= first
    assert response_cache.stats()["hits"] == 1


def test_rewritten_file_invalidates_the_cache(client, monkeypatch, tmp_path):
    live = tmp_path / "store_daily_metrics.parquet"
    shutil.copy(FIXTURE, live)
    monkeypatch.setattr(settings, "STORE_METRICS_PATH", str(live))
    before = client.get("/summary/stores").json()["stores"][0]["total_sales"]

    df = pd.read_parquet(live)
    df["total_sales"] = df["total_sales"] * 2
    df.to_parquet(live, index=False)
    stat = live.stat()
    os.utime(live, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    after = client.get("/summary/stores").json()["stores"][0]["total_sales"]
    assert after == pytest.approx(2 * before, abs=0.02)


def test_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(response_cache, "_capacity", 3)
    for i in range(5):
        response_cache.get_or_build(("k", i), lambda i=i: i)
    assert response_cache.stats()["entries"] == 3
    assert response_cache.get_or_build(("k", 4), lambda: -1) == 4
    assert response_cache.get_or_build(("k", 0), lambda: -1) == -1


def test_filtered_exception_requests_are_not_cached(client):
    """Each distinct date range would be a new entry of up to 1000 rows;
    anonymous callers could fill the instance's memory with them."""
    client.get("/summary/exceptions")
    entries = response_cache.stats()["entries"]
    for day in range(1, 29):
        client.get("/summary/exceptions", params={"start_date": f"2025-02-{day:02d}"})
    assert response_cache.stats()["entries"] == entries


def test_filtered_exceptions_are_cut_from_the_cached_whole_set(client):
    whole = client.get("/summary/exceptions").json()
    part = client.get(
        "/summary/exceptions", params={"start_date": "2025-12-01", "end_date": "2025-12-31"}
    ).json()
    expected = [i for i in whole["items"] if "2025-12-01" <= i["date"] <= "2025-12-31"]
    assert part["items"] == expected
    assert part["total"] == len(expected)


def _every_summary_page(client) -> list[str]:
    """The pages the portal reads, in its order: the indexes first, then
    one drilldown per store and per department."""
    stores = client.get("/summary/stores").json()["stores"]
    departments = client.get("/summary/departments").json()["departments"]
    return (
        ["/summary/stores", "/summary/departments", "/summary/dashboard", "/summary/exceptions"]
        + [f"/summary/stores/{s['store_id']}" for s in stores]
        + [f"/summary/departments/{d['department_id']}" for d in departments]
    )


def test_a_second_pass_over_every_page_is_served_from_the_cache(client):
    """The cache is sized from the data's store and department counts, so
    one pass over every page (38 for the bundled 24-store chain) does not
    evict its own entries."""
    pages = _every_summary_page(client)
    assert len(pages) == 4 + 24 + 10
    for path in pages:
        client.get(path)
    before = response_cache.stats()["hits"]
    for path in pages:
        assert client.get(path).status_code == 200
    assert response_cache.stats()["hits"] - before == len(pages)


def test_the_cache_never_shrinks_below_its_floor():
    response_cache.size_for(3)
    assert response_cache.capacity() == response_cache.MIN_ENTRIES
    response_cache.size_for(500)
    assert response_cache.capacity() == 500 + response_cache.HEADROOM


def test_an_entry_with_a_ttl_expires_and_one_without_does_not(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(response_cache, "clock", lambda: now[0])
    response_cache.put("short", {"a": 1}, ttl=60)
    response_cache.put("long", {"b": 2})
    now[0] += 59.9
    assert response_cache.get("short") == {"a": 1}
    now[0] += 0.1
    assert response_cache.get("short") is None
    assert response_cache.get("long") == {"b": 2}
    assert response_cache.stats()["entries"] == 1
