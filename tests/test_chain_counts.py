"""Figures that count stores, for a chain whose stores open over time.
The rules are the ETL's marts' (tests/contracts/etl_database_schema.md
section 2); the landing tables and the files must give the same.

A small chain, hand-checkable: profile suburban-family has store 1,
trading on both days, and store 2, opening on the second day; profile
value-market has only store 3, which opens after the data ends.

  day 1: store 1 sells 100.00
  day 2: store 1 sells 100.00, store 2 sells 50.00

- A trade area is listed only for a profile with store data, so
  value-market has none.
- store_count: the profile's stores open on the last day, 2.
- avg_sales_per_store: each day's sales shared among the stores that
  traded that day, summed: 100.00 / 1 + 150.00 / 2 = 175.00 (sales over
  the dimension's store count would say 250.00 / 2 = 125.00).
- A department's total_stores: stores that traded, 2, not the three in
  the dimension.
- store_days: store rows, 3, the denominator of a flag rate (two days
  times the stores listed would say 4).
"""
from datetime import date

import pandas as pd
import pytest

from app.core.config import GROCERY_FILES, settings
from app.services import response_cache

DAY_1, DAY_2 = date(2025, 6, 1), date(2025, 6, 2)


def _dims() -> pd.DataFrame:
    base = pd.read_parquet(f"{settings.GROCERY_FIXTURES_DIR}/dim_stores.parquet").iloc[:3].copy()
    base["store_id"] = [1, 2, 3]
    base["trade_area_profile"] = ["suburban-family", "suburban-family", "value-market"]
    base["open_date"] = ["2020-01-01", DAY_2.isoformat(), "2025-07-01"]
    base["close_date"] = None
    return base


def _stores() -> pd.DataFrame:
    return pd.DataFrame({
        "date": [DAY_1, DAY_2, DAY_2],
        "store_id": [1, 1, 2],
        "total_sales": [100.0, 100.0, 50.0],
        "transaction_count": [10, 10, 5],
        "avg_basket_size": [10.0, 10.0, 10.0],
        "labor_cost_pct": [0.1, 0.1, 0.1],
    })


def _departments() -> pd.DataFrame:
    return pd.DataFrame({
        "date": [DAY_1, DAY_2, DAY_2],
        "store_id": [1, 1, 2],
        "department_id": [1, 1, 1],
        "net_sales": [100.0, 100.0, 50.0],
        "transactions": [10, 10, 5],
        "units_sold": [20, 20, 10],
        "gross_margin_pct": [0.3, 0.3, 0.3],
    })


def _flags() -> pd.DataFrame:
    return pd.DataFrame({
        "date": [DAY_2],
        "store_id": [2],
        "rule_id": ["revenue_band"],
        "actual_value": [50.0],
        "expected_low": [60.0],
        "expected_high": [140.0],
        "distance_from_band": [10.0],
        "severity_score": [0.25],
        "severity_level": ["info"],
    })


@pytest.fixture
def small_chain(tmp_path, monkeypatch):
    frames = {
        "dim_stores": _dims(),
        "store_daily_metrics": _stores(),
        "department_daily_metrics": _departments(),
        "anomaly_flags": _flags(),
    }
    for name, frame in frames.items():
        path = tmp_path / GROCERY_FILES[name].filename
        frame.to_parquet(path, index=False)
        monkeypatch.setattr(settings, GROCERY_FILES[name].setting, str(path))
    response_cache.clear()
    yield
    response_cache.clear()


def test_trade_areas_count_the_stores_open_each_day(client, small_chain):
    areas = client.get("/summary/dashboard").json()["trade_areas"]
    assert areas == [{
        "trade_area_profile": "suburban-family",
        "store_count": 2,
        "total_sales": 250.0,
        "avg_sales_per_store": 175.0,
        "exception_count": 1,
    }]


def test_a_department_counts_the_stores_that_traded(client, small_chain):
    totals = client.get("/summary/departments/1").json()["totals"]
    assert (totals["store_count"], totals["total_stores"]) == (2, 2)


def test_store_days_count_the_store_rows(client, small_chain):
    assert client.get("/summary/dashboard").json()["totals"]["store_days"] == 3
    exceptions = client.get("/summary/exceptions").json()
    assert exceptions["window"] == {"start": DAY_2.isoformat(), "end": DAY_2.isoformat()}
    assert exceptions["store_days"] == 2
