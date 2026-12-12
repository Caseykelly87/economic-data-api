"""Tests for GET /dashboard-summary.

Most tests patch the service and check validation and what the route
passes to it. The totals, ranking, severity counts and daily trend are
tested on the bundled files in test_grocery_service.py, and against the
database in tests/integration/test_grocery_parity.py.
"""
from datetime import date
from unittest.mock import patch

from app.schemas.grocery import (
    DailySalesPoint,
    DashboardSummaryOut,
    SeverityCount,
    StoreRevenueRank,
)

SVC = "app.services.grocery"

def _summary(**kwargs) -> DashboardSummaryOut:
    defaults = dict(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        total_sales=12_345_678.90,
        total_transactions=320_000,
        average_labor_cost_pct=0.112,
        top_stores_by_revenue=[
            StoreRevenueRank(store_id=2, total_sales=2_500_000.00),
            StoreRevenueRank(store_id=1, total_sales=2_300_000.00),
        ],
        exception_count_by_severity=[
            SeverityCount(severity_level="info", count=14),
            SeverityCount(severity_level="warning", count=4),
            SeverityCount(severity_level="critical", count=1),
        ],
        daily_sales_trend=[
            DailySalesPoint(date=date(2026, 1, 1), total_sales=400000.0, transaction_count=10500),
        ],
        served_from="landing",
        data_through=date(2026, 1, 31),
    )
    return DashboardSummaryOut(**{**defaults, **kwargs})


def test_dashboard_top_stores_capped_at_5(client):
    """The service keeps the five highest-revenue stores, not every store.

    Runs the real service over the bundled fixtures, which hold more than
    five stores, and compares with the ranking computed from the data.
    """
    from app.services import grocery as svc

    svc._clear_grocery_caches()
    df = svc.load_store_metrics_df()
    totals = df.groupby("store_id")["total_sales"].sum()
    assert len(totals) > 5, "the cap is only exercised when there are more than five stores"
    expected = [int(i) for i in totals.sort_values(ascending=False).index[:5]]

    resp = client.get(
        f"/dashboard-summary?start_date={min(df['date'])}&end_date={max(df['date'])}"
    )

    assert resp.status_code == 200
    ranked = [r["store_id"] for r in resp.json()["top_stores_by_revenue"]]
    assert len(ranked) == 5
    assert ranked == expected


def test_dashboard_invalid_date_range_returns_400(client):
    resp = client.get("/dashboard-summary?start_date=2026-02-01&end_date=2026-01-31")
    assert resp.status_code == 400
    assert "start_date" in resp.json()["detail"].lower()


def test_dashboard_missing_dates_returns_422(client):
    assert client.get("/dashboard-summary").status_code == 422
    assert client.get("/dashboard-summary?start_date=2026-01-01").status_code == 422


def test_dashboard_invalid_date_format_returns_422(client):
    resp = client.get("/dashboard-summary?start_date=not-a-date&end_date=2026-01-31")
    assert resp.status_code == 422


def test_dashboard_dates_forwarded_to_service(client):
    with patch(f"{SVC}.get_dashboard_summary", return_value=_summary()) as mock:
        client.get("/dashboard-summary?start_date=2026-01-01&end_date=2026-01-31")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2026, 1, 1)
    assert kwargs["end_date"] == date(2026, 1, 31)
