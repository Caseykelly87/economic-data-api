"""Page summaries: everything one portal page needs in one response.

In database mode each summary is read from its dbt serving mart with
one statement (app.services.mart_summaries). When the mart cannot
answer (missing, unreadable, or behind the latest load) the builders
below compute the same figures from the landing tables; in file mode
they compute them from the bundled files. ``served_from`` in every
response says which: "mart", "landing" or "fixture".

Mart and file results are cached per data token
(app.services.response_cache). Landing results are cached for
LANDING_TTL_SECONDS only: the daily job records its run before its dbt
build, so a landing answer cached for the whole run would outlive the
build, while recomputing it on every request is what the marts exist
to avoid when the fallback lasts (before the first build, a missing
grant, a failing build). The freshness block is computed on
every response because it depends on the clock.

Arithmetic: exact decimals (app.services.exact), money rounded to 2
decimals and ratios to 6, half away from zero, once, on the final
figure. That is the serving marts' rule, so the marts, the landing
tables and the files give the same figures on every window, including
on an exact half cent.
"""
from __future__ import annotations

from collections.abc import Callable, Hashable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy.engine import Engine

from app.schemas.grocery import AnomalyFlagOut, StoreDimensionOut
from app.schemas.summaries import (
    DailyPoint,
    DashboardOut,
    DashboardTotals,
    DateWindow,
    Deduplication,
    DepartmentDailyPoint,
    DepartmentDetailOut,
    DepartmentIndexEntry,
    DepartmentPeriodKpis,
    DepartmentPeriods,
    DepartmentsOut,
    DepartmentStoreEntry,
    DepartmentTotals,
    ExceptionRowOut,
    ExceptionsOut,
    FreshnessOut,
    LastRunOut,
    SeverityCounts,
    StoreDepartmentShare,
    StoreDetailOut,
    StoreIndexEntry,
    StorePeriodKpis,
    StorePeriods,
    StoresOut,
    StoreTotals,
    TopStore,
    TradeAreaSummary,
    YoyPoint,
)
from app.services import exact, grocery_source, mart_summaries, response_cache
from app.services.grocery import opened_stores, read, store_dimension
from app.services.grocery_repository import DatabaseRepository, GroceryRepository, RowFilter
from app.services.grocery_source import DataState
from app.services.mart_summaries import TOP_STORES, MartUnavailable, NotFound
from app.services.periods import Period, compute_periods

T = TypeVar("T")

# How long a landing answer is reused. A newer load changes the data
# token and is seen at once; a mart that becomes current (its build
# finished) is served at most this long after. One minute bounds the
# fallback's cost to one computation per summary per minute per
# instance, which a cold Neon compute and the read role's 5 s statement
# timeout absorb, and the delay after a build to well under the time
# the daily job takes to warm the portal.
LANDING_TTL_SECONDS = 60

CHICAGO = ZoneInfo("America/Chicago")
STALE_AFTER_DAYS = 2
EXCEPTIONS_ROW_CAP = 1000
# Internal read size for "all rows of one store"; far above any real count.
ALL_ROWS = 1_000_000


def now() -> datetime:
    """The current time. Tests replace it to move the clock."""
    return datetime.now(UTC)


money = exact.money
_share = exact.share


def _labor_between(labor: pd.DataFrame, period: Period) -> float | None:
    mask = (labor["date"] >= period.start) & (labor["date"] <= period.end)
    return exact.mean(labor.loc[mask, "labor_cost_pct"])


def freshness(state: DataState) -> FreshnessOut:
    """The freshness block. Stale when the database's data is more than
    STALE_AFTER_DAYS old, and whenever a configured database is not
    serving: the files are then a year or more behind what it holds."""
    stale = grocery_source.database_not_serving(state)
    if state.is_database and state.data_through is not None:
        today = now().astimezone(CHICAGO).date()
        stale = (today - state.data_through).days > STALE_AFTER_DAYS
    run = state.last_run
    return FreshnessOut(
        source="database" if state.is_database else "fixture",
        reason=state.reason,  # type: ignore[arg-type]
        data_through=state.data_through,
        last_run=None
        if run is None
        else LastRunOut(
            run_id=run.run_id,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
        ),
        stale=stale,
        as_of=now(),
    )


def get_freshness() -> FreshnessOut:
    return freshness(grocery_source.resolve_state())


Body = dict[str, Any]


def _serve(
    service: str,
    args: Hashable,
    from_mart: Callable[[Engine], Body],
    from_rows: Callable[[GroceryRepository], Body],
    *,
    end: date | None = None,
    cache: bool = True,
) -> tuple[Body, FreshnessOut]:
    """The response body from the mart, the landing tables or the files,
    with ``served_from`` and ``data_through`` set, and the freshness
    block. ``end`` is the last date the request asks about; None (the
    whole loaded window, the default) reaches the present."""

    def run(repo: GroceryRepository, state: DataState) -> Body:
        def key(source: str) -> Hashable:
            return (service, args, state.token, source)

        def cached(source: str) -> Body | None:
            return response_cache.get(key(source)) if cache else None  # type: ignore[return-value]

        def store(source: str, body: Body, ttl: float | None = None) -> Body:
            body = {**body, "served_from": source}
            if cache:
                response_cache.put(key(source), body, ttl)
            return body

        if not isinstance(repo, DatabaseRepository):
            return cached("fixture") or store("fixture", from_rows(repo))
        hit = cached("mart") or cached("landing")
        if hit is not None:
            return hit
        try:
            return store("mart", from_mart(repo.engine))
        except MartUnavailable:
            return store("landing", from_rows(repo), LANDING_TTL_SECONDS)

    body, state = read(service, run, end=end)
    return {**body, "data_through": state.data_through}, freshness(state)


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{str(k): v for k, v in r.items()} for r in df.to_dict("records")]


def _window(first: Any, last: Any) -> DateWindow | None:
    return None if first is None or last is None else DateWindow(start=first, end=last)


def _between(rows: list[dict[str, Any]], period: Period) -> list[dict[str, Any]]:
    return [r for r in rows if period.start <= r["date"] <= period.end]


def _severity(counts: list[dict[str, Any]]) -> SeverityCounts:
    totals = {"info": 0, "warning": 0, "critical": 0}
    for r in counts:
        level = str(r["severity_level"])
        if level in totals:
            totals[level] += int(r["n"])
    return SeverityCounts(**totals)


def _store_names(dims: list[StoreDimensionOut]) -> dict[int, str]:
    return {d.store_id: d.store_name for d in dims}


# ---------------------------------------------------------------------------
# /summary/dashboard
# ---------------------------------------------------------------------------

def _store_period(
    daily: list[dict[str, Any]],
    labor: pd.DataFrame,
    flags: list[dict[str, Any]],
    period: Period,
) -> StorePeriodKpis:
    days = _between(daily, period)
    return StorePeriodKpis(
        start=period.start,
        end=period.end,
        total_sales=money(exact.total(r["total_sales"] for r in days)),
        total_transactions=sum(int(r["transaction_count"]) for r in days),
        avg_labor_cost_pct=_labor_between(labor, period),
        exception_count=sum(int(r["n"]) for r in _between(flags, period)),
        store_days=sum(int(r["store_rows"]) for r in days),
    )


def _trade_areas(
    dims: list[StoreDimensionOut],
    store_days: pd.DataFrame,
    flags: list[dict[str, Any]],
    last: date,
    profile_order: dict[str, int],
) -> list[TradeAreaSummary]:
    """One entry per profile with store data, as the dashboard mart
    builds it. ``store_days`` holds each store-day's sales; ``flags`` the
    flag counts inside the window; ``last`` the window's last date.

    A store counts in its profile only while it trades: store_count is
    the profile's stores open on ``last``, and sales per store shares
    each day's sales among the profile's stores that traded that day, so
    a store that opened part-way through does not dilute the days before
    it. Stores missing from the dimension are left out, as the mart's
    join leaves them out.

    Order: ``profile_order`` (display order by profile, from the ETL's
    profiles file or the dashboard mart that follows it), then profiles
    it does not list, alphabetically: the mart's rule."""
    profile_of = {d.store_id: d.trade_area_profile for d in dims}
    days: dict[tuple[str, date], list[Any]] = {}
    for row in _records(store_days):
        profile = profile_of.get(int(row["store_id"]))
        if profile is not None:
            day = days.setdefault((profile, row["date"]), [exact.ZERO, 0])
            day[0] += exact.dec(row["total_sales"])
            day[1] += 1
    sales: dict[str, Decimal] = {}
    per_store: dict[str, Decimal] = {}
    for (profile, _day), (total, stores) in days.items():
        sales[profile] = sales.get(profile, exact.ZERO) + total
        per_store[profile] = per_store.get(profile, exact.ZERO) + exact.divide(total, stores)
    open_on_last = [
        d.trade_area_profile for d in dims
        if d.open_date <= last and (d.close_date is None or d.close_date > last)
    ]
    exceptions: dict[str, int] = {}
    for flag in flags:
        profile = profile_of.get(int(flag["store_id"]))
        if profile is not None:
            exceptions[profile] = exceptions.get(profile, 0) + int(flag["n"])
    order = sorted(
        sales, key=lambda p: (p not in profile_order, profile_order.get(p, 0), p)
    )
    return [
        TradeAreaSummary(
            trade_area_profile=profile,
            store_count=open_on_last.count(profile),
            total_sales=money(sales[profile]),
            avg_sales_per_store=money(per_store[profile]),
            exception_count=exceptions.get(profile, 0),
        )
        for profile in order
    ]


def _build_dashboard(repo: GroceryRepository) -> dict[str, Any]:
    daily = _records(repo.store_daily(RowFilter()))
    dims = [store_dimension(r, daily[-1]["date"] if daily else None)
            for r in repo.dim_store_rows()]
    names = _store_names(dims)
    if not daily:
        return {
            "window": None,
            "totals": DashboardTotals(
                total_sales=0.0, total_transactions=0, avg_labor_cost_pct=None, exception_count=0,
                store_days=0,
            ),
            "severity_counts": SeverityCounts(),
            "daily_trend": [],
            "top_stores": [],
            "periods": None,
            "trade_areas": [],
        }
    first, last = daily[0]["date"], daily[-1]["date"]
    labor = repo.store_labor(RowFilter())
    flags = _records(repo.flag_counts(RowFilter(start_date=first, end_date=last)))
    stores = _records(repo.store_totals(RowFilter()))

    ranked = sorted(stores, key=lambda r: (-exact.dec(r["total_sales"]), int(r["store_id"])))
    top = [
        TopStore(
            store_id=int(r["store_id"]),
            store_name=names.get(int(r["store_id"]), f"Store {int(r['store_id'])}"),
            total_sales=money(r["total_sales"]),
        )
        for r in ranked[:TOP_STORES]
    ]

    periods = compute_periods(first, last)
    store_periods = None
    if periods is not None:
        store_periods = StorePeriods(
            recent=_store_period(daily, labor, flags, periods.recent),
            pop=None if periods.pop is None else _store_period(daily, labor, flags, periods.pop),
            yoy=None if periods.yoy is None else _store_period(daily, labor, flags, periods.yoy),
        )

    trade_areas = _trade_areas(
        dims, repo.store_day_sales(RowFilter()), flags, last, repo.profile_order()
    )
    return {
        "window": DateWindow(start=first, end=last),
        "totals": DashboardTotals(
            total_sales=money(exact.total(r["total_sales"] for r in daily)),
            total_transactions=sum(int(r["transaction_count"]) for r in daily),
            avg_labor_cost_pct=exact.mean(labor["labor_cost_pct"]),
            exception_count=sum(int(r["n"]) for r in flags),
            store_days=sum(int(r["store_rows"]) for r in daily),
        ),
        "severity_counts": _severity(flags),
        "daily_trend": [
            DailyPoint(
                date=r["date"],
                total_sales=money(r["total_sales"]),
                transaction_count=int(r["transaction_count"]),
            )
            for r in daily
        ],
        "top_stores": top,
        "periods": store_periods,
        "trade_areas": trade_areas,
    }


def get_dashboard() -> DashboardOut:
    body, fresh = _serve("summary_dashboard", (), mart_summaries.dashboard, _build_dashboard)
    return DashboardOut(**body, freshness=fresh)


# ---------------------------------------------------------------------------
# /summary/stores
# ---------------------------------------------------------------------------

def _build_stores(repo: GroceryRepository) -> dict[str, Any]:
    first, last = repo.window("store_daily_metrics")
    dims = opened_stores(repo.dim_store_rows(), last)
    totals = {int(r["store_id"]): r for r in _records(repo.store_totals(RowFilter()))}
    flags = _records(repo.flag_counts(RowFilter()))
    entries = []
    for d in dims:
        own = [r for r in flags if int(r["store_id"]) == d.store_id]
        counts = _severity(own)
        row = totals.get(d.store_id)
        entries.append(
            StoreIndexEntry(
                store_id=d.store_id,
                store_name=d.store_name,
                trade_area_profile=d.trade_area_profile,
                total_sales=money(row["total_sales"]) if row else 0.0,
                total_transactions=int(row["transaction_count"]) if row else 0,
                exception_count=counts.info + counts.warning + counts.critical,
                severity_counts=counts,
                street=d.street,
                subdivision=d.subdivision,
                city=d.city,
                zip=d.zip,
                region=d.region,
                open_date=d.open_date,
                close_date=d.close_date,
                is_open=d.is_open,
            )
        )
    return {"window": _window(first, last), "stores": entries}


# Summary pages that are not drilldowns: the dashboard, the two indexes
# and the default exceptions set.
INDEX_PAGES = 4
_drilldowns = {"stores": 0, "departments": 0}


def _size_cache(kind: str, count: int) -> None:
    """Size the response cache for one pass over every page: the index
    pages plus one drilldown per store and per department, as the two
    indexes last listed them."""
    _drilldowns[kind] = count
    response_cache.size_for(INDEX_PAGES + _drilldowns["stores"] + _drilldowns["departments"])


def get_stores() -> StoresOut:
    body, fresh = _serve("summary_stores", (), mart_summaries.stores, _build_stores)
    _size_cache("stores", len(body["stores"]))
    return StoresOut(**body, freshness=fresh)


# ---------------------------------------------------------------------------
# /summary/stores/{store_id}
# ---------------------------------------------------------------------------

def _prior_day(d: date) -> date | None:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 February
        return None


def _build_store(repo: GroceryRepository, store_id: int) -> dict[str, Any]:
    dims = opened_stores(repo.dim_store_rows(), repo.window("store_daily_metrics")[1])
    store = next((d for d in dims if d.store_id == store_id), None)
    if store is None:
        raise NotFound(f"Store {store_id} not found.")
    daily = _records(repo.store_daily(RowFilter(store_id=store_id)))
    _total, flag_rows = repo.flag_rows(RowFilter(store_id=store_id), ALL_ROWS, 0)
    anomalies = [AnomalyFlagOut.model_validate(r) for r in flag_rows]

    if not daily:
        return {
            "store": store,
            "current_year": None,
            "prior_year": None,
            "current_year_window": None,
            "totals": StoreTotals(total_sales=0.0, total_transactions=0, avg_labor_cost_pct=None),
            "exception_count": len(anomalies),
            "yoy_trend": [],
            "departments": [],
            "deduplication": Deduplication(exact_duplicate_rows_dropped=0),
            "anomalies": anomalies,
        }

    year = daily[-1]["date"].year
    current = [r for r in daily if r["date"].year == year]
    prior = {r["date"]: r["total_sales"] for r in daily if r["date"].year == year - 1}
    year_filter = RowFilter(
        store_id=store_id, start_date=date(year, 1, 1), end_date=date(year, 12, 31)
    )
    departments = _records(repo.department_totals(["department_id"], year_filter))
    department_sales = exact.total(r["net_sales"] for r in departments)

    yoy = []
    for r in current:
        before = _prior_day(r["date"])
        prior_sales = prior.get(before) if before is not None else None
        yoy.append(
            YoyPoint(
                date=r["date"],
                total_sales=money(r["total_sales"]),
                prior_year_total_sales=None if prior_sales is None else money(prior_sales),
            )
        )

    return {
        "store": store,
        "current_year": year,
        "prior_year": year - 1,
        "current_year_window": DateWindow(start=current[0]["date"], end=current[-1]["date"]),
        "totals": StoreTotals(
            total_sales=money(exact.total(r["total_sales"] for r in current)),
            total_transactions=sum(int(r["transaction_count"]) for r in current),
            avg_labor_cost_pct=_labor_between(
                repo.store_labor(RowFilter(store_id=store_id)),
                Period(date(year, 1, 1), date(year, 12, 31)),
            ),
        ),
        "exception_count": len(anomalies),
        "yoy_trend": yoy,
        "departments": [
            StoreDepartmentShare(
                department_id=int(r["department_id"]),
                net_sales=money(r["net_sales"]),
                revenue_share=_share(r["net_sales"], department_sales),
            )
            for r in departments
        ],
        "deduplication": Deduplication(
            exact_duplicate_rows_dropped=repo.department_duplicate_rows(year_filter)
        ),
        "anomalies": anomalies,
    }


def get_store(store_id: int) -> StoreDetailOut:
    body, fresh = _serve(
        "summary_store",
        store_id,
        lambda engine: mart_summaries.store(engine, store_id),
        lambda repo: _build_store(repo, store_id),
    )
    return StoreDetailOut(**body, freshness=fresh)


# ---------------------------------------------------------------------------
# /summary/departments
# ---------------------------------------------------------------------------

_margin = exact.margin


def _build_departments(repo: GroceryRepository) -> dict[str, Any]:
    overview, duplicates = repo.department_overview()
    rows = _records(overview)
    all_sales = exact.total(r["net_sales"] for r in rows)
    first, last = repo.window("department_daily_metrics")
    return {
        "window": _window(first, last),
        "departments": [
            DepartmentIndexEntry(
                department_id=int(r["department_id"]),
                net_sales=money(r["net_sales"]),
                transactions=int(r["transactions"]),
                units_sold=int(r["units_sold"]),
                store_count=int(r["store_count"]),
                gross_margin_pct=_margin(r["margin_weighted"], r["net_sales"]),
                revenue_share=_share(r["net_sales"], all_sales),
            )
            for r in rows
        ],
        "deduplication": Deduplication(exact_duplicate_rows_dropped=duplicates),
    }


def get_departments() -> DepartmentsOut:
    body, fresh = _serve(
        "summary_departments", (), mart_summaries.departments, _build_departments
    )
    _size_cache("departments", len(body["departments"]))
    return DepartmentsOut(**body, freshness=fresh)


# ---------------------------------------------------------------------------
# /summary/departments/{department_id}
# ---------------------------------------------------------------------------

def _department_period(
    own: list[dict[str, Any]], every: list[dict[str, Any]], period: Period
) -> DepartmentPeriodKpis:
    days = _between(own, period)
    sales = exact.total(r["net_sales"] for r in days)
    all_sales = exact.total(r["net_sales"] for r in _between(every, period))
    return DepartmentPeriodKpis(
        start=period.start,
        end=period.end,
        net_sales=money(sales),
        transactions=sum(int(r["transactions"]) for r in days),
        avg_daily_sales=money(exact.divide(sales, len(days))) if days else 0.0,
        revenue_share=_share(sales, all_sales),
    )


def _build_department(repo: GroceryRepository, department_id: int) -> dict[str, Any]:
    own_filter = RowFilter(department_id=department_id)
    own = _records(repo.department_totals(["date"], own_filter))
    if not own:
        raise NotFound(f"Department {department_id} not found.")
    every = _records(repo.department_totals(["date"], RowFilter()))
    by_store = _records(repo.department_totals(["store_id"], own_filter))
    dims = [store_dimension(r, None) for r in repo.dim_store_rows()]
    dim_by_id = {d.store_id: d for d in dims}

    sales = exact.total(r["net_sales"] for r in own)
    all_sales = exact.total(r["net_sales"] for r in every)
    data_first, data_last = every[0]["date"], every[-1]["date"]
    periods = compute_periods(data_first, data_last)
    department_periods = None
    if periods is not None:
        department_periods = DepartmentPeriods(
            recent=_department_period(own, every, periods.recent),
            pop=None if periods.pop is None else _department_period(own, every, periods.pop),
            yoy=None if periods.yoy is None else _department_period(own, every, periods.yoy),
        )

    stores = sorted(by_store, key=lambda r: (-exact.dec(r["net_sales"]), int(r["store_id"])))
    return {
        "department_id": department_id,
        "window": DateWindow(start=own[0]["date"], end=own[-1]["date"]),
        "data_window": DateWindow(start=data_first, end=data_last),
        "totals": DepartmentTotals(
            net_sales=money(sales),
            transactions=sum(int(r["transactions"]) for r in own),
            units_sold=sum(int(r["units_sold"]) for r in own),
            gross_margin_pct=_margin(exact.total(r["margin_weighted"] for r in own), sales),
            avg_daily_sales=money(exact.divide(sales, len(own))),
            revenue_share=_share(sales, all_sales),
            store_count=len(by_store),
            total_stores=len(repo.department_totals(["store_id"], RowFilter())),
        ),
        "periods": department_periods,
        "by_store": [
            DepartmentStoreEntry(
                store_id=int(r["store_id"]),
                store_name=dim_by_id[int(r["store_id"])].store_name
                if int(r["store_id"]) in dim_by_id
                else f"Store {int(r['store_id'])}",
                trade_area_profile=dim_by_id[int(r["store_id"])].trade_area_profile
                if int(r["store_id"]) in dim_by_id
                else "unknown",
                net_sales=money(r["net_sales"]),
                transactions=int(r["transactions"]),
            )
            for r in stores
        ],
        "daily_trend": [
            DepartmentDailyPoint(date=r["date"], net_sales=money(r["net_sales"])) for r in own
        ],
        "deduplication": Deduplication(
            exact_duplicate_rows_dropped=repo.department_duplicate_rows(own_filter)
        ),
    }


def get_department(department_id: int) -> DepartmentDetailOut:
    body, fresh = _serve(
        "summary_department",
        department_id,
        lambda engine: mart_summaries.department(engine, department_id),
        lambda repo: _build_department(repo, department_id),
    )
    return DepartmentDetailOut(**body, freshness=fresh)


# ---------------------------------------------------------------------------
# /summary/exceptions
# ---------------------------------------------------------------------------

def _build_exceptions(
    repo: GroceryRepository,
    start_date: date | None,
    end_date: date | None,
    limit: int,
    offset: int,
    severity: str | None,
    rule_id: str | None,
    store_id: int | None,
) -> dict[str, Any]:
    f = RowFilter(start_date=start_date, end_date=end_date)
    narrowed = RowFilter(
        start_date=start_date,
        end_date=end_date,
        store_id=store_id,
        severity_level=severity,
        rule_id=rule_id,
    )
    total, rows = repo.flag_rows(narrowed, limit, offset, newest_first=True)
    counts = _records(repo.flag_counts(f))
    names = _store_names([store_dimension(r, None) for r in repo.dim_store_rows()])
    dates = [r["date"] for r in counts]
    store_days = None
    if dates:
        traded = repo.store_daily(RowFilter(start_date=min(dates), end_date=max(dates)))
        store_days = sum(int(n) for n in traded["store_rows"])
    return {
        "window": _window(min(dates), max(dates)) if dates else None,
        "total": total,
        "returned": len(rows),
        "truncated": offset + len(rows) < total,
        "severity_counts": _severity(counts),
        "rule_ids": sorted({str(r["rule_id"]) for r in counts}),
        "store_ids": sorted({int(r["store_id"]) for r in counts}),
        "store_days": store_days,
        "items": [
            ExceptionRowOut(**r, store_name=names.get(int(r["store_id"]))) for r in rows
        ],
    }


def get_exceptions(
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = EXCEPTIONS_ROW_CAP,
    offset: int = 0,
    *,
    severity: str | None = None,
    rule_id: str | None = None,
    store_id: int | None = None,
) -> ExceptionsOut:
    """One page of flags, newest first, narrowed by severity, rule and
    store. ``items``, ``total``, ``returned`` and ``truncated`` follow
    the filters. The severity counts, ``rule_ids``, ``store_ids`` and
    ``store_days`` describe every flag in the date range, so the filter
    controls keep all their options. A rule or store with no flags gives
    an empty page.

    Only the default request (no dates, no filters, the first 1000 rows)
    is stored. The key carries every argument, so a filtered request can
    never be answered from another request's entry, but any other
    request is computed each time: every distinct range, filter or page
    would otherwise be a cache entry of up to 1000 rows, and anyone can
    send many of them."""
    if store_id is not None and not -(2**63) <= store_id < 2**63:
        store_id = -1  # no store has this id; keeps the value inside the database's integer range
    key = (start_date, end_date, severity, rule_id, store_id, limit, offset)
    body, fresh = _serve(
        "summary_exceptions",
        key,
        lambda engine: mart_summaries.exceptions(
            engine, start_date, end_date, limit, offset,
            severity=severity, rule_id=rule_id, store_id=store_id,
        ),
        lambda repo: _build_exceptions(
            repo, start_date, end_date, limit, offset, severity, rule_id, store_id
        ),
        end=end_date,
        cache=key == (None, None, None, None, None, EXCEPTIONS_ROW_CAP, 0),
    )
    return ExceptionsOut(**body, freshness=fresh)
