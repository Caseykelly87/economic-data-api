"""Service layer for the grocery row endpoints and /dashboard-summary.

Each call resolves the data source for the request (database or files,
see app.services.grocery_source) and reads through the matching
repository. The response is the same whichever source answered.
"""
from collections.abc import Callable
from datetime import date
from typing import Any, TypeVar

import structlog

from app.core.config import settings
from app.core.metrics import grocery_data_source_total, service_call_total
from app.schemas.grocery import (
    AnomalyFlagOut,
    DailySalesPoint,
    DashboardSummaryOut,
    DepartmentMetricOut,
    PaginatedAnomaliesOut,
    PaginatedDepartmentMetricsOut,
    PaginatedStoreMetricsOut,
    RowServedFrom,
    SeverityCount,
    StoreDimensionOut,
    StoreMetricOut,
    StoreRevenueRank,
)
from app.services import grocery_source
from app.services.grocery_files import (  # noqa: F401  # re-exported for callers and tests
    _clear_grocery_caches,
    load_anomaly_flags_df,
    load_department_metrics_df,
    load_dim_stores_df,
    load_store_metrics_df,
    probe_files,
    require_file,
)
from app.services.grocery_repository import GroceryRepository, Record, RowFilter, labor_mean
from app.services.grocery_source import DataState

SEVERITY_LEVELS = ("info", "warning", "critical")

logger = structlog.get_logger(__name__)

T = TypeVar("T")


def source_label(state: DataState) -> str:
    """Label for grocery_data_source_total and the logs: "database", or
    the file mode ("live", "fixture" or "mixed")."""
    return "database" if state.is_database else settings.grocery_data_source


def read(
    service: str, fn: Callable[[GroceryRepository, DataState], T], *, end: date | None
) -> tuple[T, DataState]:
    """Run one service read, count it and label it with its source.
    ``end`` is the last date the request asks about, None for no upper
    bound: with a configured database that is not serving, the files
    answer only a range they cover (grocery_source.require_covered)."""
    service_call_total.labels(service=service).inc()
    result, state = grocery_source.run(fn, end=end)
    grocery_data_source_total.labels(source=source_label(state)).inc()
    return result, state


def served_from(state: DataState) -> RowServedFrom:
    """The row endpoints' served_from: the landing tables or the files."""
    return "landing" if state.is_database else "fixture"


def _log_page(service: str, state: DataState, total: int, returned: int) -> None:
    logger.info(
        "service_call_completed",
        service=service,
        source=source_label(state),
        total=total,
        returned=returned,
    )


# ---------------------------------------------------------------------------
# Row endpoints
# ---------------------------------------------------------------------------

def get_store_metrics(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> PaginatedStoreMetricsOut:
    """One page of store_daily_metrics rows after filters, ordered by
    (date, store_id), with the total and the source."""
    f = RowFilter(start_date=start_date, end_date=end_date, store_id=store_id)
    (total, rows), state = read(
        "get_store_metrics", lambda repo, _s: repo.store_rows(f, limit, offset), end=end_date
    )
    items = [StoreMetricOut.model_validate(r) for r in rows]
    _log_page("get_store_metrics", state, total, len(items))
    return PaginatedStoreMetricsOut(
        total=total, limit=limit, offset=offset, items=items,
        served_from=served_from(state), data_through=state.data_through,
    )


def get_anomalies(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    severity_level: str | None = None,
    rule_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> PaginatedAnomaliesOut:
    """One page of anomaly_flags rows after filters, ordered by (date,
    store_id, rule_id), with the total and the source."""
    f = RowFilter(
        start_date=start_date,
        end_date=end_date,
        store_id=store_id,
        severity_level=severity_level,
        rule_id=rule_id,
    )
    (total, rows), state = read(
        "get_anomalies", lambda repo, _s: repo.flag_rows(f, limit, offset), end=end_date
    )
    items = [AnomalyFlagOut.model_validate(r) for r in rows]
    _log_page("get_anomalies", state, total, len(items))
    return PaginatedAnomaliesOut(
        total=total, limit=limit, offset=offset, items=items,
        served_from=served_from(state), data_through=state.data_through,
    )


def get_department_metrics(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    department_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> PaginatedDepartmentMetricsOut:
    """One page of department_daily_metrics rows after filters, ordered
    by (date, store_id, department_id), with the total and the source.
    Exact duplicate rows are served as stored."""
    f = RowFilter(
        start_date=start_date, end_date=end_date, store_id=store_id, department_id=department_id
    )
    (total, rows), state = read(
        "get_department_metrics",
        lambda repo, _s: repo.department_rows(f, limit, offset),
        end=end_date,
    )
    items = [DepartmentMetricOut.model_validate(r) for r in rows]
    _log_page("get_department_metrics", state, total, len(items))
    return PaginatedDepartmentMetricsOut(
        total=total, limit=limit, offset=offset, items=items,
        served_from=served_from(state), data_through=state.data_through,
    )


def store_dimension(row: Record, as_of: date | None) -> StoreDimensionOut:
    """One dim_stores row as served. The files hold zip and county_fips
    as integers and the dates as text; the database holds text and dates.
    Both become 5-character zero-padded strings and dates; a missing
    value (a chain without places, a store that has not closed) is null.

    A database the ETL has not migrated to revision 0005 still has
    ``address`` (a street with a house number) and none of street,
    subdivision, close_date and region: address is served as it is and
    the new fields are null. Otherwise address is the street.

    ``as_of`` is the last date of the store data: is_open says whether
    the store still trades on it."""
    street = _text(row.get("street"))
    close_date = None if _missing(row.get("close_date")) else _date(row["close_date"])
    return StoreDimensionOut(
        store_id=int(row["store_id"]),
        store_name=str(row["store_name"]),
        street=street,
        subdivision=_text(row.get("subdivision")),
        city=_text(row.get("city")),
        zip=_padded(row.get("zip")),
        county_fips=_padded(row.get("county_fips")),
        trade_area_profile=str(row["trade_area_profile"]),
        sqft=int(row["sqft"]),
        open_date=_date(row["open_date"]),
        base_daily_revenue=float(row["base_daily_revenue"]),
        close_date=close_date,
        region=_text(row.get("region")),
        address=_text(row["address"]) if "address" in row else street,
        is_open=close_date is None or as_of is None or close_date > as_of,
    )


def opened_stores(rows: list[Record], last: date | None) -> list[StoreDimensionOut]:
    """The stores that have opened by ``last``, the last date of the store
    data, in store_id order. A store that opens later has no data and is
    left out everywhere, as the ETL's marts leave it out; with no store
    data there are none."""
    if last is None:
        return []
    stores = [store_dimension(r, last) for r in rows]
    return [s for s in stores if s.open_date <= last]


def _missing(value: Any) -> bool:
    return value is None or value != value  # NaN from a parquet column with gaps


def _text(value: Any) -> str | None:
    return None if _missing(value) else str(value)


def _date(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _padded(value: Any) -> str | None:
    if _missing(value):
        return None
    return str(value).strip().zfill(5) if isinstance(value, str) else f"{int(value):05d}"


def get_dim_stores() -> tuple[list[StoreDimensionOut], DataState]:
    """The store dimension rows of the stores open by the last date of
    the store data, by store_id, and the state that answered. The list is
    as of the latest date, so it reaches the present."""
    rows, state = read("get_dim_stores", lambda repo, _s: repo.dim_store_rows(), end=None)
    items = opened_stores(rows, state.data_through)
    _log_page("get_dim_stores", state, len(items), len(items))
    return items, state


# ---------------------------------------------------------------------------
# /dashboard-summary
# ---------------------------------------------------------------------------

def get_dashboard_summary(*, start_date: date, end_date: date) -> DashboardSummaryOut:
    """KPI totals, the top five stores by sales, flag counts by severity
    and the daily sales trend for one date range."""
    f = RowFilter(start_date=start_date, end_date=end_date)

    def build(repo: GroceryRepository, state: DataState) -> DashboardSummaryOut:
        daily = repo.store_daily(f)
        labor = repo.store_labor(f)
        stores = repo.store_totals(f)
        flags = repo.flag_counts(f)

        if daily.empty:
            total_sales = 0.0
            total_transactions = 0
            avg_labor = None
            top_stores: list[StoreRevenueRank] = []
            trend: list[DailySalesPoint] = []
        else:
            total_sales = round(float(daily["total_sales"].sum()), 2)
            total_transactions = int(daily["transaction_count"].sum())
            avg_labor = labor_mean(labor["labor_cost_pct"])
            ranked = sorted(
                ((int(r["store_id"]), float(r["total_sales"])) for r in stores.to_dict("records")),
                key=lambda pair: (-pair[1], pair[0]),
            )
            top_stores = [
                StoreRevenueRank(store_id=sid, total_sales=round(sales, 2))
                for sid, sales in ranked[:5]
            ]
            trend = [
                DailySalesPoint(
                    date=r["date"],
                    total_sales=round(float(r["total_sales"]), 2),
                    transaction_count=int(r["transaction_count"]),
                )
                for r in daily.to_dict("records")
            ]

        counts = {lvl: 0 for lvl in SEVERITY_LEVELS}
        for r in flags.to_dict("records"):
            level = str(r["severity_level"])
            counts[level] = counts.get(level, 0) + int(r["n"])
        return DashboardSummaryOut(
            start_date=start_date,
            end_date=end_date,
            total_sales=total_sales,
            total_transactions=total_transactions,
            average_labor_cost_pct=avg_labor,
            top_stores_by_revenue=top_stores,
            exception_count_by_severity=[
                SeverityCount(severity_level=lvl, count=counts[lvl]) for lvl in SEVERITY_LEVELS
            ],
            daily_sales_trend=trend,
            served_from=served_from(state),
            data_through=state.data_through,
        )

    summary, state = read("get_dashboard_summary", build, end=end_date)
    logger.info(
        "service_call_completed",
        service="get_dashboard_summary",
        source=source_label(state),
        trend_points=len(summary.daily_sales_trend),
    )
    return summary
