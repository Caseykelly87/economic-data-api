"""
Tests for GET /series and GET /series/{series_id}.

Service functions are patched, so these tests check parameter validation
and what the routes pass to the service. The routes over a real database
are tested in tests/integration/test_macro_routes_postgres.py.
"""
from datetime import date
from unittest.mock import patch

from app.schemas.economic import SeriesDetailOut

SVC = "app.services.economic"


def _detail(**kwargs) -> SeriesDetailOut:
    defaults = dict(
        series_id="CPIAUCSL", series_name="Consumer Price Index", source="BLS", observations=[]
    )
    return SeriesDetailOut(**{**defaults, **kwargs})


# ---------------------------------------------------------------------------
# GET /series: list with pagination
# ---------------------------------------------------------------------------

def test_list_series_pagination_params_forwarded(client):
    with patch(f"{SVC}.get_all_series", return_value=(0, [])) as mock:
        client.get("/series?limit=10&offset=20")
    _, kwargs = mock.call_args
    assert kwargs["limit"] == 10
    assert kwargs["offset"] == 20


def test_list_series_limit_zero_returns_422(client):
    resp = client.get("/series?limit=0")
    assert resp.status_code == 422


def test_list_series_limit_too_large_returns_422(client):
    resp = client.get("/series?limit=201")
    assert resp.status_code == 422


def test_list_series_negative_offset_returns_422(client):
    resp = client.get("/series?offset=-1")
    assert resp.status_code == 422


def test_list_series_offset_at_cap_returns_200(client):
    """Structural: confirms the offset bound accepts the documented
    maximum (100_000) so the cap is exactly at the boundary, not one
    below it."""
    with patch(f"{SVC}.get_all_series", return_value=(0, [])):
        resp = client.get("/series?offset=100000")
    assert resp.status_code == 200


def test_list_series_offset_over_cap_returns_422(client):
    """Structural: confirms offsets above the cap are rejected at the
    validation layer before any DB query runs. Pins the DoS-mitigation
    bound that keeps a large offset from triggering a Postgres
    count-and-discard scan in app/services/economic.py."""
    resp = client.get("/series?offset=100001")
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# GET /series/{series_id}
# ---------------------------------------------------------------------------

def test_get_series_not_found_returns_404(client):
    with patch(f"{SVC}.get_series_by_id", return_value=None):
        resp = client.get("/series/NONEXISTENT")
    assert resp.status_code == 404


def test_get_series_date_filters_forwarded(client):
    with patch(f"{SVC}.get_series_by_id", return_value=_detail()) as mock:
        client.get("/series/CPIAUCSL?start_date=2020-01-01&end_date=2023-12-31")
    _, kwargs = mock.call_args
    assert kwargs["start_date"] == date(2020, 1, 1)
    assert kwargs["end_date"] == date(2023, 12, 31)


def test_get_series_invalid_date_returns_422(client):
    resp = client.get("/series/CPIAUCSL?start_date=not-a-date")
    assert resp.status_code == 422
