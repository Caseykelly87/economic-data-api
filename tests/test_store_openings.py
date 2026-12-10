"""A chain grows: its store dimension lists stores that have not opened
yet (and may list stores that have closed). A store counts from its
open_date to the day before its close_date.

The rule the API follows, the same as the ETL's marts: a store that has
not opened by the last date of the store data is not listed anywhere
(/dim-stores, /summary/stores) and has no page (404), so it can never
enter a figure. A store that has opened stays listed, with is_open
saying whether it still trades on that date.

These tests serve the bundled data with a store dimension that adds a
store opening after the data ends and closes another on its last day
(the bundled chain also holds stores that open after the data ends).
"""
import pandas as pd
import pytest

from app.core.config import settings
from app.services import response_cache

NOT_YET_OPEN = 99
OPENS = "2026-04-13"
CLOSING = 2
CLOSES = "2025-12-31"


@pytest.fixture
def growing_chain(tmp_path, monkeypatch):
    dims = pd.read_parquet(f"{settings.GROCERY_FIXTURES_DIR}/dim_stores.parquet")
    future = dims[dims["store_id"] == 1].copy()
    future["store_id"] = NOT_YET_OPEN
    future["store_name"] = "Knot Shore - Not Yet Open"
    future["open_date"] = OPENS
    dims = pd.concat([dims, future], ignore_index=True)
    dims.loc[dims["store_id"] == CLOSING, "close_date"] = CLOSES
    path = tmp_path / "dim_stores.parquet"
    dims.to_parquet(path, index=False)
    monkeypatch.setattr(settings, "DIM_STORES_PATH", str(path))
    response_cache.clear()
    yield dims
    response_cache.clear()


def test_a_store_not_open_by_the_last_date_is_not_a_dimension_row(client, growing_chain):
    ids = [s["store_id"] for s in client.get("/dim-stores").json()]
    opened = growing_chain["open_date"].map(str) <= CLOSES
    assert NOT_YET_OPEN not in ids
    assert ids == sorted(int(i) for i in growing_chain.loc[opened, "store_id"])


def test_a_store_not_open_yet_is_not_listed_and_has_no_page(client, growing_chain):
    stores = client.get("/summary/stores").json()["stores"]
    assert NOT_YET_OPEN not in [s["store_id"] for s in stores]
    assert client.get(f"/summary/stores/{NOT_YET_OPEN}").status_code == 404


def test_is_open_says_whether_a_listed_store_trades_on_the_last_date(client, growing_chain):
    last = client.get("/freshness").json()["data_through"]
    assert last == CLOSES
    dims = {s["store_id"]: s for s in client.get("/dim-stores").json()}
    listed = {s["store_id"]: s for s in client.get("/summary/stores").json()["stores"]}
    for by_id in (dims, listed):
        assert by_id[CLOSING]["is_open"] is False
        assert by_id[CLOSING]["close_date"] == CLOSES
        assert all(s["is_open"] for i, s in by_id.items() if i != CLOSING)
    page = client.get(f"/summary/stores/{CLOSING}").json()
    assert page["store"]["is_open"] is False
