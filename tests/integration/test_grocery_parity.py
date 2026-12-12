"""Database mode serves exactly what fixture mode serves.

The bundled files are loaded into the landing tables (tests/integration/
grocery_db.py). On that frozen window every grocery endpoint must return
the same payload, byte for byte after JSON decoding, whichever source
answers: same rows, same order, same totals.
"""
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services import grocery_source
from app.services.grocery_repository import (
    DatabaseRepository,
    FileRepository,
    RowFilter,
)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    with TestClient(app) as c:
        yield c


def _fixture_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", None)
    grocery_source.reset()


def _both(client, use_database, monkeypatch, path, params=None):
    """(database payload, fixture payload) for one request, without
    served_from, which names each source: landing and fixture (for
    /dim-stores, a list, the same is checked on X-Served-From)."""
    db_resp = client.get(path, params=params)
    assert db_resp.status_code == 200, db_resp.text
    with monkeypatch.context() as m:
        _fixture_mode(m)
        file_resp = client.get(path, params=params)
    assert file_resp.status_code == 200, file_resp.text
    from_db, from_files = db_resp.json(), file_resp.json()
    if isinstance(from_db, dict):
        assert (from_db.pop("served_from"), from_files.pop("served_from")) == (
            "landing", "fixture",
        )
    else:
        assert (db_resp.headers["X-Served-From"], file_resp.headers["X-Served-From"]) == (
            "landing", "fixture",
        )
    return from_db, from_files


def test_database_mode_is_active(client, use_database):
    state = grocery_source.resolve_state()
    assert state.source == "database"
    assert str(state.data_through) == "2025-12-31"
    assert state.last_run is not None and state.last_run.status == "succeeded"


ROW_CASES = [
    ("/store-metrics", {}),
    ("/store-metrics", {"limit": 200, "offset": 200}),
    ("/store-metrics", {"limit": 200, "offset": 5800}),
    ("/store-metrics", {"start_date": "2024-02-27", "end_date": "2024-03-02", "limit": 200}),
    ("/store-metrics", {"store_id": 4, "start_date": "2025-06-01", "limit": 37, "offset": 11}),
    ("/store-metrics", {"start_date": "2026-01-01"}),
    ("/store-metrics", {"store_id": 99}),
    ("/anomalies", {"limit": 200}),
    ("/anomalies", {"limit": 200, "offset": 400}),
    ("/anomalies", {"severity_level": "critical", "limit": 200}),
    ("/anomalies", {"rule_id": "department_reconciliation", "store_id": 2, "limit": 200}),
    ("/anomalies", {"start_date": "2025-01-01", "end_date": "2025-03-31", "limit": 7, "offset": 3}),
    ("/anomalies", {"rule_id": "revenue_band"}),
    ("/anomalies", {"store_id": 9}),
    ("/department-metrics", {}),
    ("/department-metrics", {"limit": 200, "offset": 58300}),
    ("/department-metrics", {"department_id": 3, "store_id": 5, "limit": 200, "offset": 400}),
    ("/department-metrics", {"start_date": "2024-12-30", "end_date": "2025-01-02", "limit": 200}),
    ("/department-metrics", {"department_id": 42}),
    ("/dim-stores", None),
    ("/dashboard-summary", {"start_date": "2024-01-01", "end_date": "2025-12-31"}),
    ("/dashboard-summary", {"start_date": "2025-02-01", "end_date": "2025-02-28"}),
    ("/dashboard-summary", {"start_date": "2023-01-01", "end_date": "2023-12-31"}),
]


@pytest.mark.parametrize(("path", "params"), ROW_CASES)
def test_endpoint_payloads_are_identical(client, use_database, monkeypatch, path, params):
    from_db, from_files = _both(client, use_database, monkeypatch, path, params)
    assert from_db == from_files


def test_every_store_metrics_page_is_identical(client, use_database, monkeypatch):
    """Walk the whole table the way the portal's paginator does."""
    offset = 0
    while True:
        params = {"limit": 200, "offset": offset}
        from_db, from_files = _both(client, use_database, monkeypatch, "/store-metrics", params)
        assert from_db == from_files
        offset += 200
        if offset >= from_db["total"]:
            break
    assert from_db["total"] == 16081


@pytest.mark.parametrize(
    ("method", "total"),
    [("store_rows", 16081), ("department_rows", 160665), ("flag_rows", 1289)],
)
def test_whole_tables_come_back_in_the_same_order(use_database, method, total):
    """Every row of every landing table, compared with the file in one
    read, including the exact duplicate department rows."""
    db_total, db_rows = getattr(DatabaseRepository(use_database), method)(
        RowFilter(), 100_000, 0
    )
    file_total, file_rows = getattr(FileRepository(), method)(RowFilter(), 100_000, 0)
    assert db_total == file_total == total
    assert db_rows == file_rows


def test_duplicate_department_rows_are_served_from_the_database(use_database):
    repo = DatabaseRepository(use_database)
    # The simulator injects exact duplicate department rows on purpose: 90
    # in the bundled window.
    assert repo.department_duplicate_rows(RowFilter()) == 90
    assert FileRepository().department_duplicate_rows(RowFilter()) == 90


def _plain(value):
    return value.item() if hasattr(value, "item") else value


def _expect_frames_equal(a, b):
    """Equal value for value. The money and margin sums are exact
    decimals from both sources, so they compare exactly too."""
    assert list(a.columns) == list(b.columns)
    assert len(a) == len(b)
    for column in a.columns:
        left, right = list(a[column]), list(b[column])
        if column in {"total_sales", "net_sales", "margin_weighted"}:
            assert all(isinstance(v, Decimal) for v in left + right)
        assert [_plain(v) for v in left] == [_plain(v) for v in right]


@pytest.mark.parametrize(
    "f",
    [
        RowFilter(),
        RowFilter(start_date=date(2025, 3, 1)),
        RowFilter(store_id=3),
        RowFilter(department_id=7, store_id=1),
    ],
)
def test_aggregate_reads_agree(use_database, f):
    db, files = DatabaseRepository(use_database), FileRepository()
    store_f = RowFilter(start_date=f.start_date, store_id=f.store_id)
    _expect_frames_equal(db.store_daily(store_f), files.store_daily(store_f))
    _expect_frames_equal(db.store_totals(store_f), files.store_totals(store_f))
    db_labor, file_labor = db.store_labor(store_f), files.store_labor(store_f)
    assert list(db_labor["date"]) == list(file_labor["date"])
    assert db_labor["labor_cost_pct"].tolist() == file_labor["labor_cost_pct"].tolist()
    _expect_frames_equal(db.flag_counts(store_f), files.flag_counts(store_f))
    for by in (["department_id"], ["date"], ["department_id", "store_id"]):
        _expect_frames_equal(db.department_totals(by, f), files.department_totals(by, f))
    assert db.window("department_daily_metrics") == files.window("department_daily_metrics")



def test_dashboard_summary_agrees_on_every_day_and_month(use_database, monkeypatch):
    """Single days and single months are where a mean ends in a 5 at the
    7th decimal; both sources must round it the same way."""
    from app.services import grocery as svc
    from tests.test_labor_mean import RANGES

    from_db = [svc.get_dashboard_summary(start_date=s, end_date=e) for s, e in RANGES]
    with monkeypatch.context() as m:
        _fixture_mode(m)
        from_files = [svc.get_dashboard_summary(start_date=s, end_date=e) for s, e in RANGES]
    assert grocery_source.resolve_state().is_database
    mismatched = [
        (s, e) for (s, e), a, b in zip(RANGES, from_db, from_files, strict=True)
        if a.model_dump(exclude={"served_from"}) != b.model_dump(exclude={"served_from"})
    ]
    assert mismatched == []
