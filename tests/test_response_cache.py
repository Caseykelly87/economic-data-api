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
    monkeypatch.setattr(response_cache, "MAX_ENTRIES", 3)
    for i in range(5):
        response_cache.get_or_build(("k", i), lambda i=i: i)
    assert response_cache.stats()["entries"] == 3
    assert response_cache.get_or_build(("k", 4), lambda: -1) == 4
    assert response_cache.get_or_build(("k", 0), lambda: -1) == -1
