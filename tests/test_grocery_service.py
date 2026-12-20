"""Tests for app.services.grocery.

Use the bundled demo fixtures as input; no live data path is required.
"""
import os
from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from app.core.errors import ServiceUnavailableError
from app.schemas.grocery import (
    AnomalyFlagOut,
    DashboardSummaryOut,
    StoreMetricOut,
)
from app.services import grocery as svc


@pytest.fixture(autouse=True)
def _isolate_grocery_caches():
    """Clear the parquet read caches before and after each test in this
    module. Tests that monkeypatch the resolved paths to non-existent
    directories must not see a stale cached DataFrame, and tests that
    assert disk read counts must start from a known-cold state."""
    svc._clear_grocery_caches()
    yield
    svc._clear_grocery_caches()


METRICS_COLS = {
    "date", "store_id", "total_sales", "transaction_count",
    "avg_basket_size", "labor_cost_pct",
}
FLAG_COLS = {
    "date", "store_id", "rule_id", "actual_value",
    "expected_low", "expected_high", "distance_from_band",
    "severity_score", "severity_level",
}


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def test_load_store_metrics_df_returns_dataframe():
    df = svc.load_store_metrics_df()
    assert isinstance(df, pd.DataFrame)
    assert set(df.columns) == METRICS_COLS
    # The bundled fixture is the knot-shore chain's store_daily_metrics over
    # 2024-01-01..2025-12-31: 20 stores every day, and stores 21 to 24 from
    # their opening dates, 7,660 store-days in 2024 and 8,421 in 2025.
    assert len(df) == 16081
    # The read pipeline must preserve the canonical date dtype, rows carry
    # datetime.date objects, not strings, so date-range filters compare
    # correctly against the typed query parameters.
    assert isinstance(df["date"].iloc[0], date)
    # A known store-day value read directly off the canonical parquet.
    row = df[(df["store_id"] == 1) & (df["date"] == date(2024, 7, 1))].iloc[0]
    assert row["total_sales"] == 87629.16
    assert row["transaction_count"] == 2307


def test_load_anomaly_flags_df_returns_dataframe():
    df = svc.load_anomaly_flags_df()
    assert isinstance(df, pd.DataFrame)
    assert set(df.columns) == FLAG_COLS
    # The bundled fixture is the knot-shore chain's anomaly_flags parquet.
    assert len(df) == 1289
    assert isinstance(df["date"].iloc[0], date)
    # A known flag read off the canonical parquet: store 1's
    # gross_margin_band exception on 2024-02-29, a department margin of
    # -0.2676 against the regular-row band [0.262, 0.548].
    flag = df[
        (df["store_id"] == 1)
        & (df["date"] == date(2024, 2, 29))
        & (df["rule_id"] == "gross_margin_band")
    ]
    assert len(flag) == 1
    assert flag.iloc[0]["actual_value"] == -0.2676
    assert flag.iloc[0]["expected_low"] == 0.262
    assert flag.iloc[0]["severity_level"] == "critical"


def test_load_store_metrics_raises_when_path_missing(monkeypatch):
    monkeypatch.setattr(
        svc.settings, "GROCERY_FIXTURES_DIR", "does/not/exist", raising=False
    )
    monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", None, raising=False)
    with pytest.raises(ServiceUnavailableError):
        svc.load_store_metrics_df()


def test_load_anomaly_flags_raises_when_path_missing(monkeypatch):
    monkeypatch.setattr(
        svc.settings, "GROCERY_FIXTURES_DIR", "does/not/exist", raising=False
    )
    monkeypatch.setattr(svc.settings, "ANOMALY_FLAGS_PATH", None, raising=False)
    with pytest.raises(ServiceUnavailableError):
        svc.load_anomaly_flags_df()


# ---------------------------------------------------------------------------
# get_store_metrics
# ---------------------------------------------------------------------------

def test_get_store_metrics_returns_total_and_items():
    page = svc.get_store_metrics(limit=10, offset=0)
    total, items = page.total, page.items
    assert isinstance(total, int)
    # total is the full row count, independent of the page size.
    assert total == 16081
    assert all(isinstance(item, StoreMetricOut) for item in items)
    assert len(items) == 10
    # The service sorts by (date, store_id), so the first page opens with
    # store 1 on the earliest canonical date.
    first = items[0]
    assert first.date == date(2024, 1, 1)
    assert first.store_id == 1
    assert first.total_sales == 79067.6
    assert first.transaction_count == 2089


def test_get_store_metrics_pagination_honored():
    total_full = svc.get_store_metrics(limit=1, offset=0).total
    page_a = svc.get_store_metrics(limit=5, offset=0).items
    page_b = svc.get_store_metrics(limit=5, offset=5).items
    assert total_full == 16081
    assert len(page_a) == 5
    assert len(page_b) == 5
    # Rows sort by (date, store_id). The first page is store-days 1-5 of the
    # opening date; the second picks up at store 6.
    assert [(r.date, r.store_id) for r in page_a] == [
        (date(2024, 1, 1), 1), (date(2024, 1, 1), 2), (date(2024, 1, 1), 3),
        (date(2024, 1, 1), 4), (date(2024, 1, 1), 5),
    ]
    assert [(r.date, r.store_id) for r in page_b] == [
        (date(2024, 1, 1), 6), (date(2024, 1, 1), 7), (date(2024, 1, 1), 8),
        (date(2024, 1, 1), 9), (date(2024, 1, 1), 10),
    ]


def test_get_store_metrics_date_range_filter():
    df = svc.load_store_metrics_df()
    min_date = min(df["date"])
    max_date = max(df["date"])
    total = svc.get_store_metrics(
        start_date=min_date, end_date=max_date, limit=1, offset=0
    ).total
    assert total == len(df)


def test_get_store_metrics_store_id_filter():
    page = svc.get_store_metrics(store_id=1, limit=500, offset=0)
    total, items = page.total, page.items
    assert total > 0
    for item in items:
        assert item.store_id == 1


def test_get_store_metrics_combined_filters_compose():
    df = svc.load_store_metrics_df()
    sample_date = max(df["date"])
    page = svc.get_store_metrics(
        start_date=sample_date, end_date=sample_date, store_id=2, limit=10
    )
    total, items = page.total, page.items
    assert total == 1
    assert items[0].store_id == 2
    assert items[0].date == sample_date


def test_get_store_metrics_empty_when_no_match():
    impossible = date(1900, 1, 1)
    page = svc.get_store_metrics(
        start_date=impossible, end_date=impossible
    )
    total, items = page.total, page.items
    assert total == 0
    assert items == []


# ---------------------------------------------------------------------------
# get_anomalies
# ---------------------------------------------------------------------------

def test_get_anomalies_returns_total_and_items():
    page = svc.get_anomalies(limit=500, offset=0)
    total, items = page.total, page.items
    assert isinstance(total, int)
    # Full anomaly_flags row count, whatever the page size.
    assert total == 1289
    assert len(items) == 500
    assert all(isinstance(item, AnomalyFlagOut) for item in items)
    # The service sorts by (date, store_id, rule_id); the first flag is
    # store 18's department_reconciliation flag on the first date: its
    # department rows add up to 88,808.51 against a store total of
    # 88,884.52.
    first = items[0]
    assert first.date == date(2024, 1, 1)
    assert first.store_id == 18
    assert first.rule_id == "department_reconciliation"
    assert first.actual_value == pytest.approx(88808.51)


def test_get_anomalies_severity_filter():
    df = svc.load_anomaly_flags_df()
    target = df["severity_level"].iloc[0]
    page = svc.get_anomalies(severity_level=target, limit=200, offset=0)
    total, items = page.total, page.items
    assert total > 0
    for item in items:
        assert item.severity_level == target


def test_get_anomalies_rule_filter():
    df = svc.load_anomaly_flags_df()
    target = df["rule_id"].iloc[0]
    page = svc.get_anomalies(rule_id=target, limit=200, offset=0)
    total, items = page.total, page.items
    assert total > 0
    for item in items:
        assert item.rule_id == target


def test_get_anomalies_date_range_filter():
    df = svc.load_anomaly_flags_df()
    min_date = min(df["date"])
    max_date = max(df["date"])
    total = svc.get_anomalies(start_date=min_date, end_date=max_date, limit=1).total
    assert total == len(df)


def test_get_anomalies_store_id_filter():
    df = svc.load_anomaly_flags_df()
    target = int(df["store_id"].iloc[0])
    page = svc.get_anomalies(store_id=target, limit=200)
    total, items = page.total, page.items
    assert total > 0
    for item in items:
        assert item.store_id == target


def test_get_anomalies_pagination_honored():
    page_a = svc.get_anomalies(limit=2, offset=0).items
    page_b = svc.get_anomalies(limit=2, offset=2).items
    assert len(page_a) == 2
    assert len(page_b) == 2
    # Rows sort by (date, store_id, rule_id); offset=2 advances exactly two
    # rows into that ordering. Store 7 on 2024-01-03 carries four flags,
    # so the second page falls inside one store-day and the rule_id
    # tiebreak decides the order.
    assert [(f.date, f.store_id, f.rule_id) for f in page_a] == [
        (date(2024, 1, 1), 18, "department_reconciliation"),
        (date(2024, 1, 3), 7, "department_coverage"),
    ]
    assert [(f.date, f.store_id, f.rule_id) for f in page_b] == [
        (date(2024, 1, 3), 7, "labor_pct_band"),
        (date(2024, 1, 3), 7, "revenue_band"),
    ]


def test_get_anomalies_empty_when_no_match():
    impossible = date(1900, 1, 1)
    page = svc.get_anomalies(start_date=impossible, end_date=impossible)
    total, items = page.total, page.items
    assert total == 0
    assert items == []


# ---------------------------------------------------------------------------
# get_dashboard_summary
# ---------------------------------------------------------------------------

def test_dashboard_summary_returns_pydantic_model():
    df = svc.load_store_metrics_df()
    start = min(df["date"])
    end = max(df["date"])
    summary = svc.get_dashboard_summary(start_date=start, end_date=end)
    assert isinstance(summary, DashboardSummaryOut)


def test_dashboard_summary_required_fields():
    df = svc.load_store_metrics_df()
    start = min(df["date"])
    end = max(df["date"])
    s = svc.get_dashboard_summary(start_date=start, end_date=end)
    assert s.start_date == start
    assert s.end_date == end
    # Totals are independently derived by aggregating the canonical parquet,
    # matching the rounding the service applies, rather than snapshotting
    # whatever the summary currently emits.
    assert s.total_sales == round(float(df["total_sales"].sum()), 2)
    assert s.total_transactions == int(df["transaction_count"].sum())
    assert s.average_labor_cost_pct == round(
        float(df["labor_cost_pct"].mean()), 6
    )


def test_dashboard_summary_top_stores_capped_at_5():
    df = svc.load_store_metrics_df()
    start = min(df["date"])
    end = max(df["date"])
    s = svc.get_dashboard_summary(start_date=start, end_date=end)
    assert len(s.top_stores_by_revenue) <= 5
    sales = [r.total_sales for r in s.top_stores_by_revenue]
    assert sales == sorted(sales, reverse=True)


def test_dashboard_summary_severity_counts_include_all_levels():
    df = svc.load_store_metrics_df()
    start = min(df["date"])
    end = max(df["date"])
    s = svc.get_dashboard_summary(start_date=start, end_date=end)
    levels = {entry.severity_level for entry in s.exception_count_by_severity}
    assert {"info", "warning", "critical"}.issubset(levels)


def test_dashboard_summary_severity_zeros_when_empty_range():
    impossible = date(1900, 1, 1)
    s = svc.get_dashboard_summary(start_date=impossible, end_date=impossible)
    counts = {e.severity_level: e.count for e in s.exception_count_by_severity}
    assert counts == {"info": 0, "warning": 0, "critical": 0}


def test_dashboard_summary_daily_trend_one_per_day():
    df = svc.load_store_metrics_df()
    sorted_dates = sorted(df["date"].unique())
    start = sorted_dates[0]
    end = sorted_dates[6]
    s = svc.get_dashboard_summary(start_date=start, end_date=end)
    assert len(s.daily_sales_trend) == 7
    assert s.daily_sales_trend[0].date == start
    assert s.daily_sales_trend[-1].date == end


def test_dashboard_summary_empty_range_zero_totals():
    impossible = date(1900, 1, 1)
    s = svc.get_dashboard_summary(start_date=impossible, end_date=impossible)
    assert s.total_sales == 0
    assert s.total_transactions == 0
    assert s.average_labor_cost_pct is None
    assert s.top_stores_by_revenue == []
    assert s.daily_sales_trend == []


# ---------------------------------------------------------------------------
# Parquet read caching
# ---------------------------------------------------------------------------

def test_load_store_metrics_df_caches_across_calls():
    """A second call to load_store_metrics_df with
    the same resolved path must hit the lru_cache, not re-read the
    parquet from disk. The assertion is on the underlying pd.read_parquet
    call count, that the public loader's signature still returns a
    DataFrame is covered elsewhere."""
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_store_metrics_df()
        svc.load_store_metrics_df()
        assert mock_read.call_count == 1


def test_load_anomaly_flags_df_caches_across_calls():
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_anomaly_flags_df()
        svc.load_anomaly_flags_df()
        assert mock_read.call_count == 1


def test_load_department_metrics_df_caches_across_calls():
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_department_metrics_df()
        svc.load_department_metrics_df()
        assert mock_read.call_count == 1


def test_load_dim_stores_df_caches_across_calls():
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_dim_stores_df()
        svc.load_dim_stores_df()
        assert mock_read.call_count == 1


def test_clear_grocery_caches_forces_reload():
    """After _clear_grocery_caches() the next
    loader call must re-read from disk. Without this guarantee the
    fixture-vs-live mode-flip tests would silently serve stale cached
    DataFrames when the resolved path stays the same string."""
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_store_metrics_df()
        assert mock_read.call_count == 1
        svc._clear_grocery_caches()
        svc.load_store_metrics_df()
        assert mock_read.call_count == 2


def test_load_caches_keyed_on_resolved_path(monkeypatch, tmp_path):
    """When the resolved path changes (the
    fixture/live mode-flip case), the cache key changes and the next
    read serves the new file. Without re-keying on the path string, a
    test that flips STORE_METRICS_PATH would keep getting the prior
    DataFrame even though the underlying file is different."""
    # First read against the bundled fixture path.
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.load_store_metrics_df()
        assert mock_read.call_count == 1

        # Copy the same parquet to a new path and flip the live setting.
        # The bytes are identical but the path string differs, so the
        # cache must serve a fresh read at the new key.
        src = svc.settings.resolved_store_metrics_path
        dest = tmp_path / "store_daily_metrics.parquet"
        dest.write_bytes(__import__("pathlib").Path(src).read_bytes())
        monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", str(dest), raising=False)

        svc.load_store_metrics_df()
        assert mock_read.call_count == 2


def _write_store_metrics(path, total_sales: float, rows: int = 1) -> None:
    pd.DataFrame(
        {
            "date": [date(2024, 1, 1 + i) for i in range(rows)],
            "store_id": [1] * rows,
            "total_sales": [total_sales] * rows,
            "transaction_count": [100] * rows,
            "avg_basket_size": [10.0] * rows,
            "labor_cost_pct": [0.1] * rows,
        }
    ).to_parquet(path)


def test_live_file_rewritten_in_place_is_served_without_restart(monkeypatch, tmp_path):
    """The ETL rewrites its canonical files at the same path. The next
    request after a rewrite must serve the new contents."""
    live = tmp_path / "store_daily_metrics.parquet"
    _write_store_metrics(live, total_sales=1.0)
    monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", str(live), raising=False)

    before = svc.get_store_metrics().items
    assert [item.total_sales for item in before] == [1.0]

    _write_store_metrics(live, total_sales=2.0, rows=2)

    page = svc.get_store_metrics()
    total, after = page.total, page.items
    assert total == 2
    assert [item.total_sales for item in after] == [2.0, 2.0]


def test_a_file_replaced_during_the_read_is_not_cached_under_the_old_key(monkeypatch, tmp_path):
    """The cache key is the file's time and size from before the read. If
    the file is replaced between that stat and the read, the frame read
    is the new file's, and caching it under the old file's key would
    serve it again whenever a file with that time and size is back."""
    live = tmp_path / "store_daily_metrics.parquet"
    _write_store_metrics(live, total_sales=1.0)
    monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", str(live), raising=False)
    first = live.read_bytes()
    first_stat = live.stat()
    real_read = pd.read_parquet

    def replaced_just_before_the_read(path, *args, **kwargs):
        _write_store_metrics(live, total_sales=2.0, rows=2)
        return real_read(path, *args, **kwargs)

    with patch("app.services.grocery_files.pd.read_parquet", replaced_just_before_the_read):
        during = svc.load_store_metrics_df()
    assert during["total_sales"].tolist() == [2.0, 2.0]

    # The first file comes back with its own time and size, as a restore
    # that keeps timestamps would leave it.
    live.write_bytes(first)
    os.utime(live, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns))
    assert svc.load_store_metrics_df()["total_sales"].tolist() == [1.0]


def test_same_size_rewrite_is_detected_by_mtime(monkeypatch, tmp_path):
    """A rewrite that keeps the byte size identical is still picked up,
    because the cache key includes the modification time."""
    live = tmp_path / "store_daily_metrics.parquet"
    _write_store_metrics(live, total_sales=1.0)
    monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", str(live), raising=False)
    first_size = live.stat().st_size
    assert svc.get_store_metrics().items[0].total_sales == 1.0

    _write_store_metrics(live, total_sales=3.0)
    assert live.stat().st_size == first_size
    # Filesystem timestamps can be coarse; move the mtime forward the way
    # a later nightly run would.
    stat = live.stat()
    os.utime(live, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert svc.get_store_metrics().items[0].total_sales == 3.0


def test_unchanged_live_file_is_read_once(monkeypatch, tmp_path):
    live = tmp_path / "store_daily_metrics.parquet"
    _write_store_metrics(live, total_sales=1.0)
    monkeypatch.setattr(svc.settings, "STORE_METRICS_PATH", str(live), raising=False)
    with patch("app.services.grocery_files.pd.read_parquet", wraps=pd.read_parquet) as mock_read:
        svc.get_store_metrics()
        svc.get_store_metrics()
    assert mock_read.call_count == 1


def test_missing_grocery_file_returns_503_without_revealing_the_path(client, tmp_path):
    with patch.object(svc.settings, "GROCERY_FIXTURES_DIR", str(tmp_path / "gone")):
        resp = client.get("/store-metrics")
    assert resp.status_code == 503
    assert resp.json() == {"detail": "Grocery data file store_daily_metrics is not available."}
