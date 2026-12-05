"""Summary figures are rounded from exact decimals, half away from zero.

That is the rule the serving marts follow (Postgres ``round`` on
numeric), and the fallback over the landing tables and the bundled files
must give the same figures as the marts on every window. The cases that
matter are exact half cents: an average over two stores or two days
lands on one about half the time, and a float sum of the two amounts
can fall just below it.

49,720,573.33 + 33,803,870.12 = 83,524,443.45 exactly, but the float sum
is 83,524,443.44999999, so the float average rounds to .72; the exact
average is 41,762,221.725 and rounds to .73.
"""
from datetime import date

import pandas as pd
import pytest

from app.core.config import settings
from app.services import exact, response_cache
from app.services.grocery import _clear_grocery_caches

A, B = 49_720_573.33, 33_803_870.12
EXACT_AVERAGE = 41_762_221.73
DAY_1, DAY_2 = date(2024, 1, 1), date(2024, 1, 2)
FIXTURES = "app/fixtures"


def test_the_example_really_drifts():
    assert round((A + B) / 2, 2) == 41_762_221.72


@pytest.mark.parametrize(
    ("value", "rounded"),
    [("0.005", 0.01), ("0.015", 0.02), ("0.025", 0.03), ("-0.005", -0.01), ("1.004999", 1.0)],
)
def test_money_rounds_half_away_from_zero(value, rounded):
    from decimal import Decimal

    assert exact.money(Decimal(value)) == rounded


def test_ratio_rounds_half_away_from_zero():
    from decimal import Decimal

    assert exact.ratio(Decimal("0.1199125")) == 0.119913
    assert exact.ratio(Decimal("0.1199135")) == 0.119914


def test_floats_are_read_as_the_decimal_they_spell():
    assert exact.total([0.1, 0.2]) == exact.dec(0.3)
    assert 0.1 + 0.2 != 0.3


def test_share_and_margin_of_nothing():
    assert exact.share(5, 0) == 0.0
    assert exact.margin(5, 0) is None


def test_mean_skips_missing_values_and_is_none_when_all_are_missing():
    assert exact.mean([0.1, None, float("nan"), 0.2]) == 0.15
    assert exact.mean([None, float("nan")]) is None


@pytest.fixture
def two_store_chain(tmp_path, monkeypatch):
    """Two stores of one trade area whose sales add up to an odd cent,
    on two days of one department, written as live files."""
    dims = pd.read_parquet(f"{FIXTURES}/dim_stores.parquet").head(2).copy()
    dims["trade_area_profile"] = "value-market"
    first, second = (int(s) for s in dims["store_id"])

    stores = pd.read_parquet(f"{FIXTURES}/store_daily_metrics.parquet")
    stores = stores[(stores["date"] == DAY_1) & stores["store_id"].isin([first, second])].copy()
    stores["total_sales"] = [A, B]

    departments = pd.read_parquet(f"{FIXTURES}/department_daily_metrics.parquet")
    departments = departments[
        departments["date"].isin([DAY_1, DAY_2])
        & (departments["store_id"] == first)
        & (departments["department_id"] == 1)
    ].copy()
    departments["net_sales"] = [A, B]

    flags = pd.read_parquet(f"{FIXTURES}/anomaly_flags.parquet").head(0)

    for setting, name, frame in [
        ("DIM_STORES_PATH", "dim_stores", dims),
        ("STORE_METRICS_PATH", "store_daily_metrics", stores),
        ("DEPARTMENT_METRICS_PATH", "department_daily_metrics", departments),
        ("ANOMALY_FLAGS_PATH", "anomaly_flags", flags),
    ]:
        path = tmp_path / f"{name}.parquet"
        frame.to_parquet(path, index=False)
        monkeypatch.setattr(settings, setting, str(path))
    monkeypatch.setattr(settings, "DATABASE_URL", None)
    _clear_grocery_caches()
    response_cache.clear()
    yield
    _clear_grocery_caches()
    response_cache.clear()


def test_a_trade_area_average_on_a_half_cent_rounds_up(client, two_store_chain):
    areas = client.get("/summary/dashboard").json()["trade_areas"]
    assert [(a["store_count"], a["avg_sales_per_store"]) for a in areas] == [
        (2, EXACT_AVERAGE)
    ]


def test_a_department_daily_average_on_a_half_cent_rounds_up(client, two_store_chain):
    body = client.get("/summary/departments/1").json()
    assert body["totals"]["avg_daily_sales"] == EXACT_AVERAGE
    assert body["periods"]["recent"]["avg_daily_sales"] == EXACT_AVERAGE
