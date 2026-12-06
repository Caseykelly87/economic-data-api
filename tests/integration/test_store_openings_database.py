"""Store openings in database mode: the landing fallback applies the
marts' rule (tests/test_store_openings.py states it for the files). A
store in grocery.dim_stores that has not opened by the last loaded date
is not listed and has no page; a listed store says whether it trades.
"""
from collections.abc import Iterator

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import mart_summaries, response_cache
from tests.integration import grocery_db

NOT_YET_OPEN = 99
CLOSING = 2


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


def _unavailable(*_args, **_kwargs):
    raise mart_summaries.MartUnavailable("any", "forced by the test")


@pytest.fixture
def growing_chain(use_database, restore_canonical, monkeypatch) -> pd.DataFrame:
    dims = pd.read_parquet(grocery_db.FIXTURES / "dim_stores.parquet")
    future = dims[dims["store_id"] == 1].copy()
    future["store_id"] = NOT_YET_OPEN
    future["open_date"] = "2026-04-13"
    dims = pd.concat([dims, future], ignore_index=True)
    dims.loc[dims["store_id"] == CLOSING, "close_date"] = "2025-12-31"
    with use_database.begin() as conn:
        grocery_db.insert_dim_stores(conn, dims)
    monkeypatch.setattr(mart_summaries, "_read", _unavailable)
    return dims


def test_landing_lists_only_stores_open_by_the_last_date(client, growing_chain):
    dims = client.get("/dim-stores").json()
    stores = client.get("/summary/stores").json()
    assert stores["served_from"] == "landing"
    for listed in (dims, stores["stores"]):
        ids = [s["store_id"] for s in listed]
        assert NOT_YET_OPEN not in ids
        assert {s["store_id"]: s["is_open"] for s in listed}[CLOSING] is False
        assert all(s["is_open"] for s in listed if s["store_id"] != CLOSING)
    assert client.get(f"/summary/stores/{NOT_YET_OPEN}").status_code == 404
    assert client.get(f"/summary/stores/{CLOSING}").json()["store"]["is_open"] is False
