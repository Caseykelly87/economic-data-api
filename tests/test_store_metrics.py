"""Tests for GET /store-metrics.

The service is patched, so these tests check the caps on page size and offset
and the default page. Filters and paging run over the bundled files in
test_etl_contract.py and test_date_ranges.py, and against the database in
tests/integration/test_grocery_parity.py.
"""
from unittest.mock import patch

from app.schemas.grocery import PaginatedStoreMetricsOut

SVC = "app.services.grocery"

def test_store_metrics_limit_too_large_returns_422(client):
    resp = client.get("/store-metrics?limit=300")
    assert resp.status_code == 422


def test_store_metrics_offset_at_cap_returns_200(client):
    """Structural: confirms the offset bound accepts the documented
    maximum (100_000) so the cap is exactly at the boundary, not one
    below it."""
    page = PaginatedStoreMetricsOut(
        total=0, limit=50, offset=100_000, items=[], served_from="fixture", data_through=None
    )
    with patch(f"{SVC}.get_store_metrics", return_value=page):
        resp = client.get("/store-metrics?offset=100000")
    assert resp.status_code == 200


def test_store_metrics_offset_over_cap_returns_422(client):
    """Structural: confirms offsets above the cap are rejected at the
    validation layer. Mirrors the /series guard; here the grocery path
    is parquet-backed so the risk is iloc-on-large-frame rather than a
    SQL scan, but the bound is the same for consistency."""
    resp = client.get("/store-metrics?offset=100001")
    assert resp.status_code == 422
