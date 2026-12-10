"""Store and department ids are data, not part of the API's shape.

A new store or department in the data must be servable without a code
change, so the row endpoints accept any positive id and answer an id
the data does not have with an empty page.
"""
import pytest


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/store-metrics", {"store_id": 999}),
        ("/anomalies", {"store_id": 998}),
        ("/department-metrics", {"store_id": 99}),
        ("/department-metrics", {"department_id": 11}),
    ],
)
def test_unknown_id_returns_an_empty_page(client, path, params):
    resp = client.get(path, params=params)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["items"] == []


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/store-metrics", {"store_id": 0}),
        ("/anomalies", {"store_id": -1}),
        ("/department-metrics", {"department_id": 0}),
    ],
)
def test_ids_below_one_are_still_rejected(client, path, params):
    assert client.get(path, params=params).status_code == 422
