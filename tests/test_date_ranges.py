"""Every endpoint that takes start_date and end_date rejects a range that
ends before it starts, with the same 400 the dashboard summary uses,
instead of answering 200 with no rows."""
import pytest

INVERTED = {"start_date": "2025-12-01", "end_date": "2024-01-01"}
DETAIL = "start_date must be on or before end_date."


@pytest.mark.parametrize(
    "path",
    [
        "/store-metrics",
        "/anomalies",
        "/department-metrics",
        "/dashboard-summary",
        "/series/CPIAUCSL",
        "/metrics/inflation",
        "/metrics/unemployment",
        "/metrics/gdp",
    ],
)
def test_inverted_date_range_returns_400(client, path):
    resp = client.get(path, params=INVERTED)
    assert resp.status_code == 400
    assert resp.json() == {"detail": DETAIL}


def test_single_day_range_is_accepted(client):
    one_day = {"start_date": "2024-07-01", "end_date": "2024-07-01"}
    resp = client.get("/store-metrics", params=one_day)
    assert resp.status_code == 200
    # The 20 stores of the opening chain and store 21, open since 2024-04-22.
    assert resp.json()["total"] == 21
