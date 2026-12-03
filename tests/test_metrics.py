"""
Tests for GET /metrics/inflation, /metrics/unemployment, and /metrics/gdp.

Service functions are patched, so these tests check what the routes pass
to the service. The routes over a real database are tested in
tests/integration/test_macro_routes_postgres.py.
"""
from datetime import date
from unittest.mock import patch

SVC = "app.services.economic"


# ---------------------------------------------------------------------------
# GET /metrics/inflation
# ---------------------------------------------------------------------------

def test_inflation_date_filters_forwarded(client):
    with patch(f"{SVC}.get_inflation_series", return_value=[]) as mock:
        client.get("/metrics/inflation?start_date=2020-01-01&end_date=2023-12-31")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2020, 1, 1)
    assert kwargs["end_date"] == date(2023, 12, 31)


def test_inflation_series_id_filter_forwarded(client):
    with patch(f"{SVC}.get_inflation_series", return_value=[]) as mock:
        client.get("/metrics/inflation?series_id=CPIAUCSL")
    _, kwargs = mock.call_args
    assert kwargs["series_id"] == "CPIAUCSL"


# ---------------------------------------------------------------------------
# GET /metrics/unemployment
# ---------------------------------------------------------------------------

def test_unemployment_date_filters_forwarded(client):
    with patch(f"{SVC}.get_unemployment_series", return_value=[]) as mock:
        client.get("/metrics/unemployment?start_date=2021-01-01&series_id=UNRATE")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2021, 1, 1)
    assert kwargs["series_id"] == "UNRATE"


# ---------------------------------------------------------------------------
# GET /metrics/gdp
# ---------------------------------------------------------------------------

def test_gdp_date_filters_forwarded(client):
    with patch(f"{SVC}.get_gdp_series", return_value=[]) as mock:
        client.get("/metrics/gdp?start_date=2020-01-01&end_date=2025-01-01&series_id=GDPC1")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2020, 1, 1)
    assert kwargs["end_date"] == date(2025, 1, 1)
    assert kwargs["series_id"] == "GDPC1"
