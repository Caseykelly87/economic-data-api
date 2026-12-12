"""Page summaries on the bundled files.

The expected numbers are computed here straight from the parquet files
with pandas, independently of the service, and state the business rules
the portal relies on: sums over the whole window, margins weighted by
net sales, exact duplicate department rows dropped before any sum.
"""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.services import response_cache, summaries
from app.services.grocery_source import DataState, RunInfo

FIXTURES = "app/fixtures"
LAST_DATE = date(2025, 12, 31)


@pytest.fixture(scope="module")
def frames():
    return {
        name: pd.read_parquet(f"{FIXTURES}/{name}.parquet")
        for name in ("store_daily_metrics", "department_daily_metrics", "anomaly_flags",
                     "dim_stores")
    }


@pytest.fixture(scope="module")
def opened(frames):
    """The stores open by the last date, by id: the ones the summaries list."""
    dims = frames["dim_stores"]
    return dims[dims["open_date"].map(str) <= LAST_DATE.isoformat()].sort_values("store_id")


@pytest.fixture(autouse=True)
def fresh_cache():
    response_cache.clear()
    yield
    response_cache.clear()


def test_dashboard_totals_cover_the_whole_window(client, frames):
    body = client.get("/summary/dashboard").json()
    stores, flags = frames["store_daily_metrics"], frames["anomaly_flags"]
    assert body["window"] == {"start": "2024-01-01", "end": "2025-12-31"}
    assert body["totals"]["total_sales"] == round(stores["total_sales"].sum(), 2)
    assert body["totals"]["total_transactions"] == int(stores["transaction_count"].sum())
    assert body["totals"]["avg_labor_cost_pct"] == round(stores["labor_cost_pct"].mean(), 6)
    assert body["totals"]["exception_count"] == len(flags)
    assert body["totals"]["store_days"] == len(stores)
    assert body["severity_counts"] == flags["severity_level"].value_counts().to_dict()
    assert len(body["daily_trend"]) == 731


def test_dashboard_periods_sum_the_rows_in_each_period(client, frames):
    periods = client.get("/summary/dashboard").json()["periods"]
    stores, flags = frames["store_daily_metrics"], frames["anomaly_flags"]
    for key in ("recent", "pop", "yoy"):
        p = periods[key]
        start, end = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
        rows = stores[(stores["date"] >= start) & (stores["date"] <= end)]
        assert p["total_sales"] == round(rows["total_sales"].sum(), 2)
        assert p["total_transactions"] == int(rows["transaction_count"].sum())
        in_period = flags[(flags["date"] >= start) & (flags["date"] <= end)]
        assert p["exception_count"] == len(in_period)


def test_top_stores_are_the_five_largest_by_sales_with_names(client, frames):
    top = client.get("/summary/dashboard").json()["top_stores"]
    sales = frames["store_daily_metrics"].groupby("store_id")["total_sales"].sum()
    assert [t["store_id"] for t in top] == list(sales.sort_values(ascending=False).index[:5])
    assert top[0]["store_name"] == "Knot Shore - Chesterfield"


def test_trade_areas_add_up_to_the_chain(client, frames, opened):
    body = client.get("/summary/dashboard").json()
    areas = body["trade_areas"]
    assert [a["trade_area_profile"] for a in areas] == [
        "suburban-family", "urban-dense", "value-market",
    ]
    assert sum(a["store_count"] for a in areas) == len(opened)
    assert sum(a["total_sales"] for a in areas) == pytest.approx(
        body["totals"]["total_sales"], abs=0.05
    )
    assert sum(a["exception_count"] for a in areas) == len(frames["anomaly_flags"])


def test_stores_index_lists_every_open_store_with_its_totals_and_flags(client, frames, opened):
    stores = client.get("/summary/stores").json()["stores"]
    assert [s["store_id"] for s in stores] == list(opened["store_id"])
    flags, rows = frames["anomaly_flags"], frames["store_daily_metrics"]
    for s in stores:
        own = flags[flags["store_id"] == s["store_id"]]
        assert s["exception_count"] == len(own)
        assert sum(s["severity_counts"].values()) == len(own)
        sales = rows[rows["store_id"] == s["store_id"]]["total_sales"].sum()
        assert s["total_sales"] == round(sales, 2)
    assert sum(s["total_sales"] for s in stores) == pytest.approx(
        rows["total_sales"].sum(), abs=0.1
    )


def test_store_detail_shows_the_latest_year_against_the_one_before(client, frames):
    body = client.get("/summary/stores/3").json()
    rows = frames["store_daily_metrics"]
    rows = rows[rows["store_id"] == 3]
    current = rows[rows["date"] >= date(2025, 1, 1)]
    assert (body["current_year"], body["prior_year"]) == (2025, 2024)
    assert body["current_year_window"] == {"start": "2025-01-01", "end": "2025-12-31"}
    assert body["totals"]["total_sales"] == round(current["total_sales"].sum(), 2)
    assert len(body["yoy_trend"]) == 365
    first = body["yoy_trend"][0]
    prior = rows[rows["date"] == date(2024, 1, 1)]["total_sales"].iloc[0]
    assert first["date"] == "2025-01-01"
    assert first["prior_year_total_sales"] == round(prior, 2)
    flags = frames["anomaly_flags"]
    assert body["exception_count"] == len(flags[flags["store_id"] == 3])
    assert [a["date"] for a in body["anomalies"]] == sorted(a["date"] for a in body["anomalies"])


def test_store_department_mix_drops_exact_duplicates_and_shares_sum_to_one(client, frames):
    body = client.get("/summary/stores/3").json()
    depts = frames["department_daily_metrics"]
    year = depts[(depts["store_id"] == 3) & (depts["date"] >= date(2025, 1, 1))]
    unique = year.drop_duplicates()
    assert body["deduplication"]["exact_duplicate_rows_dropped"] == len(year) - len(unique)
    by_dept = unique.groupby("department_id")["net_sales"].sum()
    assert [d["net_sales"] for d in body["departments"]] == [round(v, 2) for v in by_dept]
    assert sum(d["revenue_share"] for d in body["departments"]) == pytest.approx(1, abs=1e-5)


def test_departments_index_weights_margin_by_sales_after_dropping_duplicates(client, frames):
    body = client.get("/summary/departments").json()
    unique = frames["department_daily_metrics"].drop_duplicates()
    dropped = len(frames["department_daily_metrics"]) - len(unique)
    assert body["deduplication"]["exact_duplicate_rows_dropped"] == dropped > 0
    for entry in body["departments"]:
        rows = unique[unique["department_id"] == entry["department_id"]]
        weighted = (rows["net_sales"] * rows["gross_margin_pct"]).sum() / rows["net_sales"].sum()
        assert entry["gross_margin_pct"] == round(weighted, 6)
        assert entry["net_sales"] == round(rows["net_sales"].sum(), 2)
        assert entry["store_count"] == rows["store_id"].nunique()
    assert sum(d["revenue_share"] for d in body["departments"]) == pytest.approx(1, abs=1e-5)


def test_weighted_margin_differs_from_the_simple_mean(client, frames):
    """The reason the field is weighted: a simple mean of daily margins
    gives small days as much say as large ones."""
    entry = client.get("/summary/departments").json()["departments"][0]
    unique = frames["department_daily_metrics"].drop_duplicates()
    simple = unique[unique["department_id"] == entry["department_id"]]["gross_margin_pct"].mean()
    assert entry["gross_margin_pct"] != round(simple, 6)


def test_department_detail_totals_periods_and_stores(client, frames):
    body = client.get("/summary/departments/4").json()
    unique = frames["department_daily_metrics"].drop_duplicates()
    own = unique[unique["department_id"] == 4]
    assert body["totals"]["net_sales"] == round(own["net_sales"].sum(), 2)
    assert body["totals"]["avg_daily_sales"] == round(
        own["net_sales"].sum() / own["date"].nunique(), 2
    )
    assert body["totals"]["total_stores"] == unique["store_id"].nunique()
    assert body["totals"]["revenue_share"] == round(
        own["net_sales"].sum() / unique["net_sales"].sum(), 6
    )
    recent = body["periods"]["recent"]
    assert (recent["start"], recent["end"]) == ("2025-10-01", "2025-12-31")
    sales = [s["net_sales"] for s in body["by_store"]]
    assert sales == sorted(sales, reverse=True)
    assert len(body["daily_trend"]) == own["date"].nunique()


def test_exceptions_are_newest_first_with_store_names(client, frames):
    flags = frames["anomaly_flags"]
    body = client.get("/summary/exceptions").json()
    assert len(flags) > summaries.EXCEPTIONS_ROW_CAP
    assert (body["total"], body["returned"], body["truncated"]) == (
        len(flags), summaries.EXCEPTIONS_ROW_CAP, True,
    )
    dates = [i["date"] for i in body["items"]]
    assert dates == sorted(dates, reverse=True)
    assert all(i["store_name"].startswith("Knot Shore") for i in body["items"])
    assert sum(body["severity_counts"].values()) == len(flags)
    assert body["store_ids"] == sorted(int(s) for s in flags["store_id"].unique())


def test_exceptions_over_the_limit_are_truncated_to_the_newest(client, frames):
    body = client.get("/summary/exceptions", params={"limit": 10}).json()
    total = len(frames["anomaly_flags"])
    assert (body["total"], body["returned"], body["truncated"]) == (total, 10, True)
    assert body["items"][0]["date"] == "2025-12-31"
    assert sum(body["severity_counts"].values()) == total


def test_exception_pages_join_up_to_the_whole_set(client, frames):
    total = len(frames["anomaly_flags"])
    first = client.get("/summary/exceptions").json()
    pages = [
        client.get("/summary/exceptions", params={"limit": 200, "offset": offset}).json()
        for offset in range(0, total, 200)
    ]
    assert [p["returned"] for p in pages] == [200] * (len(pages) - 1) + [total % 200 or 200]
    assert [p["truncated"] for p in pages] == [True] * (len(pages) - 1) + [False]
    joined = [item for p in pages for item in p["items"]]
    assert len(joined) == total
    assert joined[: summaries.EXCEPTIONS_ROW_CAP] == first["items"]
    for page in pages:
        # Totals, counts and filter values describe every flag, not the page.
        for key in ("window", "total", "severity_counts", "rule_ids", "store_ids", "store_days"):
            assert page[key] == first[key]


def test_an_offset_past_the_end_returns_no_rows_and_is_not_truncated(client, frames):
    total = len(frames["anomaly_flags"])
    body = client.get("/summary/exceptions", params={"offset": total}).json()
    assert (body["total"], body["returned"], body["truncated"], body["items"]) == (
        total, 0, False, []
    )


def test_exception_paging_applies_after_the_date_filter(client):
    params = {"start_date": "2025-12-01", "end_date": "2025-12-31"}
    month = client.get("/summary/exceptions", params=params).json()
    page = client.get("/summary/exceptions", params={**params, "limit": 3, "offset": 2}).json()
    assert page["total"] == month["total"] > 5
    assert page["items"] == month["items"][2:5]
    assert page["truncated"] is True


def test_the_default_exceptions_call_equals_the_first_full_page(client):
    plain = client.get("/summary/exceptions").json()
    explicit = client.get("/summary/exceptions", params={"limit": 1000, "offset": 0}).json()
    for body in (plain, explicit):
        body["freshness"].pop("as_of")
    assert plain == explicit


def test_only_the_default_exceptions_request_is_cached(client):
    client.get("/summary/exceptions", params={"limit": 50, "offset": 50})
    assert response_cache.stats()["entries"] == 0
    client.get("/summary/exceptions")
    assert response_cache.stats()["entries"] == 1


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 1001}, {"limit": "ten"}, {"offset": -1}, {"offset": 100_001}],
)
def test_exception_paging_rejects_values_out_of_range(client, params):
    assert client.get("/summary/exceptions", params=params).status_code == 422


def test_exceptions_filter_by_date_and_reject_an_inverted_range(client):
    body = client.get(
        "/summary/exceptions", params={"start_date": "2025-12-01", "end_date": "2025-12-31"}
    ).json()
    assert all("2025-12-01" <= i["date"] <= "2025-12-31" for i in body["items"])
    assert body["window"]["end"] <= "2025-12-31"
    resp = client.get(
        "/summary/exceptions", params={"start_date": "2025-12-31", "end_date": "2025-12-01"}
    )
    assert resp.status_code == 400


def _exceptions(client, **params):
    resp = client.get("/summary/exceptions", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_exceptions_filter_by_severity_rule_and_store_together(client, frames):
    flags = frames["anomaly_flags"]
    rule = flags["rule_id"].value_counts().index[0]
    store = int(flags.loc[flags["rule_id"] == rule, "store_id"].value_counts().index[0])
    expected = flags[
        (flags["severity_level"] == "warning")
        & (flags["rule_id"] == rule)
        & (flags["store_id"] == store)
    ]
    assert 0 < len(expected) < len(flags)
    body = _exceptions(client, severity="warning", rule_id=rule, store_id=store)
    assert (body["total"], body["returned"], body["truncated"]) == (
        len(expected), len(expected), False,
    )
    assert {(i["severity_level"], i["rule_id"], i["store_id"]) for i in body["items"]} == {
        ("warning", rule, store)
    }
    assert [i["date"] for i in body["items"]] == sorted(expected["date"].map(str), reverse=True)


def test_each_exceptions_filter_alone_narrows_the_total(client, frames):
    flags = frames["anomaly_flags"]
    for column, param, value in (
        ("severity_level", "severity", "critical"),
        ("rule_id", "rule_id", flags["rule_id"].iloc[0]),
        ("store_id", "store_id", int(flags["store_id"].iloc[0])),
    ):
        body = _exceptions(client, **{param: value})
        assert body["total"] == int((flags[column] == value).sum()) < len(flags)


def test_filter_options_describe_the_whole_date_window_not_the_filtered_page(client, frames):
    flags = frames["anomaly_flags"]
    whole = _exceptions(client, limit=1)
    store = int(flags["store_id"].iloc[0])
    filtered = _exceptions(client, severity="critical", store_id=store, limit=1)
    assert filtered["total"] < whole["total"]
    for key in ("window", "severity_counts", "rule_ids", "store_ids", "store_days"):
        assert filtered[key] == whole[key]
    assert sum(filtered["severity_counts"].values()) == whole["total"]


def test_filtered_exceptions_page_and_report_truncation_after_the_filter(client, frames):
    flags = frames["anomaly_flags"]
    store = int(flags["store_id"].value_counts().index[0])
    total = int((flags["store_id"] == store).sum())
    assert total > 12
    everything = _exceptions(client, store_id=store)["items"]
    page = _exceptions(client, store_id=store, limit=5, offset=5)
    assert page["items"] == everything[5:10]
    assert (page["total"], page["returned"], page["truncated"]) == (total, 5, True)
    last = _exceptions(client, store_id=store, limit=5, offset=total - 2)
    assert (last["returned"], last["truncated"]) == (2, False)


def test_filters_combine_with_the_date_range(client, frames):
    flags = frames["anomaly_flags"]
    dates = flags["date"].map(str)
    expected = flags[(dates >= "2025-12-01") & (flags["severity_level"] == "critical")]
    body = _exceptions(client, severity="critical", start_date="2025-12-01")
    assert body["total"] == len(expected)
    assert body["window"]["start"] >= "2025-12-01"


@pytest.mark.parametrize(
    "params",
    [{"rule_id": "no_such_rule"}, {"store_id": 999}, {"store_id": 0}, {"store_id": -3},
     {"store_id": 10**30}],
)
def test_an_unknown_rule_or_store_gives_an_empty_page_not_an_error(client, params):
    whole = _exceptions(client, limit=1)
    body = _exceptions(client, **params)
    assert (body["total"], body["returned"], body["truncated"], body["items"]) == (0, 0, False, [])
    # The controls still list every option.
    assert body["rule_ids"] == whole["rule_ids"]
    assert body["store_ids"] == whole["store_ids"]


@pytest.mark.parametrize(
    "params",
    [{"severity": "fatal"}, {"severity": "WARNING"}, {"severity": ""}, {"store_id": "one"}],
)
def test_an_unknown_severity_or_a_non_integer_store_is_422(client, params):
    assert client.get("/summary/exceptions", params=params).status_code == 422


def test_a_filtered_exceptions_request_never_reuses_the_cached_whole_set(client):
    whole = _exceptions(client)
    assert response_cache.stats()["entries"] == 1
    critical = _exceptions(client, severity="critical")
    assert critical["total"] < whole["total"]
    assert response_cache.stats()["entries"] == 1


@pytest.mark.parametrize("path", ["/summary/stores/99", "/summary/departments/99"])
def test_unknown_drilldown_is_404(client, path):
    assert client.get(path).status_code == 404


def test_every_summary_carries_the_fixture_freshness(client):
    for path in ("/summary/dashboard", "/summary/stores", "/summary/departments",
                 "/summary/exceptions", "/summary/stores/1", "/summary/departments/1"):
        fresh = client.get(path).json()["freshness"]
        assert fresh["source"] == "fixture"
        assert fresh["data_through"] == "2025-12-31"
        assert fresh["stale"] is False
        assert fresh["last_run"] is None


def _state(data_through: date) -> DataState:
    run = RunInfo(7, "succeeded", None, None)
    return DataState("database", None, data_through, run, ("database", data_through, 7))


@pytest.mark.parametrize(
    ("chicago_now", "stale"),
    [
        # 2026-12-03 00:30 in Chicago is 06:30 UTC; data through 12-01 is two days back.
        (datetime(2026, 12, 3, 6, 30, tzinfo=timezone.utc), False),
        # 2026-12-04 00:30 in Chicago: three days back.
        (datetime(2026, 12, 4, 6, 30, tzinfo=timezone.utc), True),
        # 2026-12-04 03:00 UTC is still 12-03 in Chicago.
        (datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc), False),
    ],
)
def test_stale_is_more_than_two_days_behind_the_chicago_date(monkeypatch, chicago_now, stale):
    monkeypatch.setattr(summaries, "now", lambda: chicago_now)
    fresh = summaries.freshness(_state(date(2026, 12, 1)))
    assert fresh.stale is stale
    assert fresh.last_run is not None and fresh.last_run.run_id == 7


def test_files_with_no_database_configured_are_never_stale(monkeypatch):
    monkeypatch.setattr(
        summaries, "now", lambda: datetime(2030, 1, 1, tzinfo=timezone.utc) + timedelta(days=1)
    )
    state = DataState("fixture", "not_configured", date(2025, 12, 31), None, ("fixture",))
    assert summaries.freshness(state).stale is False


@pytest.mark.parametrize("reason", ["unreachable", "error", "empty"])
def test_files_standing_in_for_a_configured_database_are_stale(reason):
    """The database holds data the files do not, so their answer cannot
    be current, whatever the clock says."""
    state = DataState("fixture", reason, date(2025, 12, 31), None, ("fixture",))
    fresh = summaries.freshness(state)
    assert (fresh.stale, fresh.reason) == (True, reason)


FIRST_STORE = int(pd.read_parquet(f"{FIXTURES}/dim_stores.parquet")["store_id"].min())
FIRST_DEPARTMENT = int(
    pd.read_parquet(f"{FIXTURES}/department_daily_metrics.parquet")["department_id"].min()
)


@pytest.mark.parametrize(
    "path",
    ["/summary/dashboard", "/summary/stores", f"/summary/stores/{FIRST_STORE}",
     "/summary/departments", f"/summary/departments/{FIRST_DEPARTMENT}", "/summary/exceptions",
     "/summary/exceptions?limit=3"],
)
def test_file_mode_says_the_fixture_answered(client, path):
    body = client.get(path).json()
    assert (body["served_from"], body["freshness"]["source"]) == ("fixture", "fixture")
