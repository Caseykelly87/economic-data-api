"""Tests for GET /store-metrics.

The service is patched, so these tests check parameter validation and
what the route passes to the service. The route runs over the bundled
files in test_etl_contract.py and test_date_ranges.py, and against the
database in tests/integration/test_grocery_parity.py.
"""
from datetime import date
from unittest.mock import patch

SVC = "app.services.grocery"

def test_store_metrics_date_filters_forwarded(client):
    with patch(f"{SVC}.get_store_metrics", return_value=(0, [])) as mock:
        client.get("/store-metrics?start_date=2026-01-01&end_date=2026-01-31")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2026, 1, 1)
    assert kwargs["end_date"] == date(2026, 1, 31)


def test_store_metrics_store_id_filter_forwarded(client):
    with patch(f"{SVC}.get_store_metrics", return_value=(0, [])) as mock:
        client.get("/store-metrics?store_id=3")
    _, kwargs = mock.call_args
    assert kwargs["store_id"] == 3


def test_store_metrics_limit_offset_forwarded(client):
    with patch(f"{SVC}.get_store_metrics", return_value=(0, [])) as mock:
        client.get("/store-metrics?limit=25&offset=50")
    _, kwargs = mock.call_args
    assert kwargs["limit"] == 25
    assert kwargs["offset"] == 50


def test_store_metrics_limit_zero_returns_422(client):
    resp = client.get("/store-metrics?limit=0")
    assert resp.status_code == 422


def test_store_metrics_limit_too_large_returns_422(client):
    resp = client.get("/store-metrics?limit=300")
    assert resp.status_code == 422


def test_store_metrics_invalid_date_returns_422(client):
    resp = client.get("/store-metrics?start_date=not-a-date")
    assert resp.status_code == 422


def test_store_metrics_negative_offset_returns_422(client):
    resp = client.get("/store-metrics?offset=-1")
    assert resp.status_code == 422


def test_store_metrics_offset_at_cap_returns_200(client):
    """Structural: confirms the offset bound accepts the documented
    maximum (100_000) so the cap is exactly at the boundary, not one
    below it."""
    with patch(f"{SVC}.get_store_metrics", return_value=(0, [])):
        resp = client.get("/store-metrics?offset=100000")
    assert resp.status_code == 200


def test_store_metrics_offset_over_cap_returns_422(client):
    """Structural: confirms offsets above the cap are rejected at the
    validation layer. Mirrors the /series guard; here the grocery path
    is parquet-backed so the risk is iloc-on-large-frame rather than a
    SQL scan, but the bound is the same for consistency."""
    resp = client.get("/store-metrics?offset=100001")
    assert resp.status_code == 422
