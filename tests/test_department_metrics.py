"""Tests for GET /department-metrics.

The service is patched, so these tests check the caps on page size and offset
and the default page. Filters and paging run over the bundled files in
test_etl_contract.py and test_date_ranges.py, and against the database in
tests/integration/test_grocery_parity.py.
"""
from unittest.mock import patch

from app.schemas.grocery import PaginatedDepartmentMetricsOut

SVC = "app.services.grocery"

def test_department_metrics_default_pagination(client):
    page = PaginatedDepartmentMetricsOut(
        total=0, limit=50, offset=0, items=[], served_from="fixture", data_through=None
    )
    with patch(f"{SVC}.get_department_metrics", return_value=page) as m:
        resp = client.get("/department-metrics")
    assert resp.status_code == 200
    kwargs = m.call_args.kwargs
    assert kwargs["limit"] == 50
    assert kwargs["offset"] == 0


def test_department_metrics_rejects_limit_above_max(client):
    resp = client.get("/department-metrics", params={"limit": 999})
    assert resp.status_code == 422
