"""The page-size cap of GET /anomalies. Filters and paging run over the
bundled files in test_department_duplicates.py and test_etl_contract.py,
and against the database in tests/integration/test_grocery_parity.py."""


def test_anomalies_limit_too_large_returns_422(client):
    resp = client.get("/anomalies?limit=300")
    assert resp.status_code == 422
