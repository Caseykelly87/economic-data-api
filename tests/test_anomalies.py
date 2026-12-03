"""Tests for GET /anomalies.

The service is patched, so these tests check parameter validation and
what the route passes to the service. The route runs over the bundled
files in test_department_duplicates.py and test_etl_contract.py, and
against the database in tests/integration/test_grocery_parity.py.
"""
from datetime import date
from unittest.mock import patch

import pytest

SVC = "app.services.grocery"

def test_anomalies_date_filters_forwarded(client):
    with patch(f"{SVC}.get_anomalies", return_value=(0, [])) as mock:
        client.get("/anomalies?start_date=2026-01-01&end_date=2026-01-31")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2026, 1, 1)
    assert kwargs["end_date"] == date(2026, 1, 31)


def test_anomalies_store_id_filter_forwarded(client):
    with patch(f"{SVC}.get_anomalies", return_value=(0, [])) as mock:
        client.get("/anomalies?store_id=4")
    _, kwargs = mock.call_args
    assert kwargs["store_id"] == 4


def test_anomalies_severity_filter_forwarded(client):
    with patch(f"{SVC}.get_anomalies", return_value=(0, [])) as mock:
        client.get("/anomalies?severity_level=critical")
    _, kwargs = mock.call_args
    assert kwargs["severity_level"] == "critical"


@pytest.mark.parametrize(
    "rule_id",
    [
        "revenue_band",
        "labor_pct_band",
        "avg_ticket_band",
        "transactions_band",
        "yoy_comp",
        "revenue_zscore_28d",
        "department_coverage",
        "gross_margin_band",
        "department_reconciliation",
    ],
)
def test_anomalies_rule_filter_forwarded(client, rule_id):
    with patch(f"{SVC}.get_anomalies", return_value=(0, [])) as mock:
        resp = client.get(f"/anomalies?rule_id={rule_id}")
    assert resp.status_code == 200
    _, kwargs = mock.call_args
    assert kwargs["rule_id"] == rule_id


def test_anomalies_limit_offset_forwarded(client):
    with patch(f"{SVC}.get_anomalies", return_value=(0, [])) as mock:
        client.get("/anomalies?limit=10&offset=20")
    _, kwargs = mock.call_args
    assert kwargs["limit"] == 10
    assert kwargs["offset"] == 20


def test_anomalies_invalid_severity_returns_422(client):
    resp = client.get("/anomalies?severity_level=catastrophic")
    assert resp.status_code == 422


def test_anomalies_invalid_rule_returns_422(client):
    resp = client.get("/anomalies?rule_id=bogus_rule")
    assert resp.status_code == 422


def test_anomalies_limit_zero_returns_422(client):
    resp = client.get("/anomalies?limit=0")
    assert resp.status_code == 422


def test_anomalies_limit_too_large_returns_422(client):
    resp = client.get("/anomalies?limit=300")
    assert resp.status_code == 422


def test_anomalies_invalid_date_returns_422(client):
    resp = client.get("/anomalies?start_date=not-a-date")
    assert resp.status_code == 422
