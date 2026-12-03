"""The macro routes, end to end, against a real PostgreSQL database.

No dependency is overridden: get_db builds its engine from the DB_*
settings, so the connection settings, the session handling and the SQL
all run as they do in a deployment.
"""
import pytest

ALL_IDS = ["AHETPI", "CPIAUCSL", "GDP", "PAYEMS", "UNRATE"]


# --- series ----------------------------------------------------------------

def test_series_listing_pages_are_stable_and_do_not_overlap(pg_client):
    seen = []
    for offset in (0, 2, 4):
        resp = pg_client.get("/series", params={"limit": 2, "offset": offset})
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 5
        assert body["limit"] == 2 and body["offset"] == offset
        seen.extend(item["series_id"] for item in body["items"])
    assert seen == ALL_IDS


def test_the_same_page_requested_twice_is_identical(pg_client):
    first = pg_client.get("/series", params={"limit": 3, "offset": 1}).json()
    second = pg_client.get("/series", params={"limit": 3, "offset": 1}).json()
    assert first == second
    assert [i["series_id"] for i in first["items"]] == ["CPIAUCSL", "GDP", "PAYEMS"]


def test_series_detail_filters_observations_by_date(pg_client):
    resp = pg_client.get(
        "/series/CPIAUCSL", params={"start_date": "2024-02-01", "end_date": "2024-03-31"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["series_name"] == "Consumer Price Index"
    assert body["observations"] == [
        {"observation_date": "2024-02-01", "value": 311.0},
        {"observation_date": "2024-03-01", "value": 312.0},
    ]


def test_series_detail_without_filters_skips_the_malformed_date(pg_client):
    body = pg_client.get("/series/CPIAUCSL").json()
    assert len(body["observations"]) == 4


def test_unknown_series_is_404(pg_client):
    resp = pg_client.get("/series/NOPE")
    assert resp.status_code == 404
    assert "NOPE" in resp.json()["detail"]


def test_inverted_date_range_is_400_before_the_database_is_asked(pg_client):
    resp = pg_client.get(
        "/series/CPIAUCSL", params={"start_date": "2024-03-01", "end_date": "2024-01-01"}
    )
    assert resp.status_code == 400


# --- metrics and insights ---------------------------------------------------

def test_inflation_route_filters_by_series_and_date(pg_client):
    resp = pg_client.get(
        "/metrics/inflation", params={"series_id": "CPIAUCSL", "start_date": "2024-02-01"}
    )
    assert resp.status_code == 200
    (series,) = resp.json()
    assert series["series_id"] == "CPIAUCSL"
    assert series["latest_date"] == "2024-03-01"
    assert [o["value"] for o in series["observations"]] == [311.0, 312.0]


def test_unemployment_and_gdp_routes_return_their_series(pg_client):
    labor = pg_client.get("/metrics/unemployment").json()
    assert [s["series_id"] for s in labor] == ["PAYEMS", "UNRATE"]
    gdp = pg_client.get("/metrics/gdp", params={"end_date": "2023-12-31"}).json()
    assert [s["latest_value"] for s in gdp] == [27940.0]


def test_summary_route_returns_the_indicators(pg_client):
    resp = pg_client.get("/insights/summary")
    assert resp.status_code == 200
    indicators = resp.json()["indicators"]
    assert [i["series_id"] for i in indicators] == ["CPIAUCSL", "GDP", "UNRATE"]
    assert indicators[0]["latest_value"] == 312.0


# --- an empty database -------------------------------------------------------

def test_series_listing_on_an_empty_database(empty_pg_client):
    resp = empty_pg_client.get("/series")
    assert resp.status_code == 200
    assert resp.json() == {"total": 0, "limit": 50, "offset": 0, "items": []}


def test_series_detail_on_an_empty_database_is_404(empty_pg_client):
    assert empty_pg_client.get("/series/CPIAUCSL").status_code == 404


@pytest.mark.parametrize("path", ["/metrics/inflation", "/metrics/unemployment", "/metrics/gdp"])
def test_metric_routes_on_an_empty_database_return_an_empty_list(empty_pg_client, path):
    resp = empty_pg_client.get(path)
    assert resp.status_code == 200
    assert resp.json() == []


def test_summary_on_an_empty_database_has_no_indicators(empty_pg_client):
    resp = empty_pg_client.get("/insights/summary")
    assert resp.status_code == 200
    assert resp.json() == {"indicators": []}


# --- health -------------------------------------------------------------------

@pytest.mark.parametrize("client_fixture", ["pg_client", "empty_pg_client"])
def test_health_reports_the_macro_pipeline_healthy_when_connected(client_fixture, request):
    client = request.getfixturevalue(client_fixture)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["macro_pipeline"] == {"status": "healthy", "last_refresh": None}
    assert body["status"] == "healthy"
