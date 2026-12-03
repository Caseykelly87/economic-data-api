"""Tests for GET /department-metrics.

The service is patched, so these tests check parameter validation and
what the route passes to the service. The route runs over the bundled
files in test_department_duplicates.py and test_etl_contract.py, and
against the database in tests/integration/test_grocery_parity.py.
"""
from datetime import date
from unittest.mock import patch

SVC = "app.services.grocery"

def test_department_metrics_default_pagination(client):
    with patch(f"{SVC}.get_department_metrics", return_value=(0, [])) as m:
        resp = client.get("/department-metrics")
    assert resp.status_code == 200
    kwargs = m.call_args.kwargs
    assert kwargs["limit"] == 50
    assert kwargs["offset"] == 0


def test_department_metrics_passes_filters_to_service(client):
    with patch(f"{SVC}.get_department_metrics", return_value=(0, [])) as m:
        resp = client.get(
            "/department-metrics",
            params={
                "start_date": "2025-07-01",
                "end_date": "2025-07-31",
                "store_id": 3,
                "department_id": 5,
                "limit": 25,
                "offset": 10,
            },
        )
    assert resp.status_code == 200
    kwargs = m.call_args.kwargs
    assert kwargs["start_date"] == date(2025, 7, 1)
    assert kwargs["end_date"] == date(2025, 7, 31)
    assert kwargs["store_id"] == 3
    assert kwargs["department_id"] == 5
    assert kwargs["limit"] == 25
    assert kwargs["offset"] == 10


def test_department_metrics_rejects_ids_below_one(client):
    for params in ({"store_id": 0}, {"department_id": 0}):
        assert client.get("/department-metrics", params=params).status_code == 422


def test_department_metrics_rejects_negative_offset(client):
    resp = client.get("/department-metrics", params={"offset": -1})
    assert resp.status_code == 422


def test_department_metrics_rejects_limit_above_max(client):
    resp = client.get("/department-metrics", params={"limit": 999})
    assert resp.status_code == 422
