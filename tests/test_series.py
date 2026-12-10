"""
Tests for GET /series and GET /series/{series_id}.

Service functions are patched, so these tests check the page-size and
offset caps and the 404 for an unknown series. The routes over a real database
are tested in tests/integration/test_macro_routes_postgres.py.
"""
from unittest.mock import patch

SVC = "app.services.economic"


# ---------------------------------------------------------------------------
# GET /series: list with pagination
# ---------------------------------------------------------------------------

def test_list_series_limit_too_large_returns_422(client):
    resp = client.get("/series?limit=201")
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

