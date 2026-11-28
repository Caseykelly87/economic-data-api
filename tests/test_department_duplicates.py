"""Department rows are not unique on (date, store_id, department_id).

The simulation injects exact duplicate department rows on some store-days
(the duplicate_row anomaly), and the ETL keeps them in the canonical file
so detection can flag them. The API serves the file as it is: it does not
drop or merge them, and it computes nothing from department rows. These
tests pin that behaviour and the consequence for clients that sum
department rows.
"""
from collections import Counter
from datetime import date

import pandas as pd
import pytest

from app.services import grocery as svc

# Store 7 on 2024-02-03 carries an injected duplicate of department 8.
DUP_DATE = "2024-02-03"
DUP_STORE = 7


@pytest.fixture(autouse=True)
def _isolate_grocery_caches():
    svc._clear_grocery_caches()
    yield
    svc._clear_grocery_caches()


def _day(client):
    return client.get(
        "/department-metrics",
        params={"start_date": DUP_DATE, "end_date": DUP_DATE, "store_id": DUP_STORE},
    ).json()


def test_duplicate_department_rows_are_served_as_in_the_file(client):
    body = _day(client)
    assert body["total"] == 11
    department_ids = Counter(item["department_id"] for item in body["items"])
    assert department_ids[8] == 2
    first, second = [item for item in body["items"] if item["department_id"] == 8]
    assert first == second


def test_summing_a_duplicated_day_overstates_the_store_total(client):
    """A client that sums department net_sales double-counts the duplicate;
    dropping exact duplicates first recovers the store-day total."""
    items = _day(client)["items"]
    store_total = client.get(
        "/store-metrics",
        params={"start_date": DUP_DATE, "end_date": DUP_DATE, "store_id": DUP_STORE},
    ).json()["items"][0]["total_sales"]

    raw_sum = round(sum(i["net_sales"] for i in items), 2)
    unique_rows = {tuple(sorted(i.items())) for i in items}
    dedup_sum = round(sum(dict(row)["net_sales"] for row in unique_rows), 2)

    assert raw_sum == 76433.63
    assert dedup_sum == store_total == 69673.76


def test_duplicated_day_is_flagged_by_detection(client):
    flags = client.get(
        "/anomalies",
        params={"start_date": DUP_DATE, "end_date": DUP_DATE, "store_id": DUP_STORE},
    ).json()["items"]
    assert {f["rule_id"] for f in flags} >= {"department_coverage", "department_reconciliation"}


def test_paging_through_a_store_returns_every_row_once_including_duplicates(client):
    """Ties on the sort key (the duplicate rows) must not make pages
    repeat or drop rows."""
    df = pd.read_parquet(svc.settings.resolved_department_metrics_path)
    expected = Counter(
        tuple(r.values())
        for r in df[df["store_id"] == DUP_STORE].to_dict(orient="records")
    )

    served: Counter = Counter()
    offset = 0
    while True:
        body = client.get(
            "/department-metrics",
            params={"store_id": DUP_STORE, "limit": 200, "offset": offset},
        ).json()
        for item in body["items"]:
            served[(
                date.fromisoformat(item["date"]), item["store_id"], item["department_id"],
                item["net_sales"], item["transactions"], item["units_sold"],
                item["gross_margin_pct"],
            )] += 1
        offset += 200
        if offset >= body["total"]:
            break

    assert served == expected
