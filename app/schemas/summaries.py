"""Response models for /freshness and the /summary/* page endpoints.

Money is rounded to 2 decimals and ratios to 6 in every aggregate, so
the database and the files give the same numbers. Margins are weighted
by net sales. Department figures are computed after dropping exact
duplicate rows, and each response says how many were dropped.
"""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.grocery import DATA_THROUGH, AnomalyFlagOut, StoreDimensionOut

ServedFrom = Literal["mart", "landing", "fixture"]

SERVED_FROM = Field(
    description="What answered: 'mart' (the ETL's serving mart, the normal case in "
    "database mode), 'landing' (the same figures computed from the landing tables, "
    "because the mart is missing, unreadable or behind the latest load) or 'fixture' "
    "(the bundled files)."
)


class LastRunOut(BaseModel):
    run_id: int
    status: str
    started_at: datetime | None
    finished_at: datetime | None


class FreshnessOut(BaseModel):
    source: Literal["database", "fixture"] = Field(
        description="Where this response's grocery data came from."
    )
    reason: Literal["not_configured", "unreachable", "error", "empty"] | None = Field(
        description="Why the bundled files are served; null in database mode. "
        "'error' means the database answered with an error (a missing grant or a "
        "bad query), not that it was unreachable."
    )
    data_through: date | None = Field(description="Latest date in the store daily metrics.")
    last_run: LastRunOut | None = Field(
        description="Latest pipeline run; null in fixture mode or before the first run."
    )
    stale: bool = Field(
        description="True when the data cannot be current: in database mode, data_through is "
        "more than 2 days before today's date in America/Chicago; with a database configured "
        "but not serving (reason set), always. False for files with no database configured."
    )
    as_of: datetime


class DateWindow(BaseModel):
    start: date
    end: date


class SeverityCounts(BaseModel):
    info: int = 0
    warning: int = 0
    critical: int = 0


class Deduplication(BaseModel):
    exact_duplicate_rows_dropped: int = Field(
        description="Department rows identical in every field to an earlier row, left out "
        "of the sums."
    )


# --- dashboard -------------------------------------------------------------

STORE_DAYS = Field(
    description="Store-days traded (store rows) in the window or period: the denominator of a "
    "flag rate when stores open and close."
)


class DashboardTotals(BaseModel):
    total_sales: float
    total_transactions: int
    avg_labor_cost_pct: float | None
    exception_count: int
    store_days: int = STORE_DAYS


class DailyPoint(BaseModel):
    date: date
    total_sales: float
    transaction_count: int


class TopStore(BaseModel):
    store_id: int
    store_name: str
    total_sales: float


class StorePeriodKpis(BaseModel):
    start: date
    end: date
    total_sales: float
    total_transactions: int
    avg_labor_cost_pct: float | None
    exception_count: int
    store_days: int = STORE_DAYS


ALL_STORES = (
    "Whole-chain figures over every store that traded in the period, including stores "
    "that opened since the period compared with: a change between periods includes "
    "openings, not only same-store growth."
)


class StorePeriods(BaseModel):
    __doc__ = ALL_STORES + " store_days says how many store-days each period holds."

    recent: StorePeriodKpis
    pop: StorePeriodKpis | None = Field(
        description="The three months before recent, all stores trading then. " + ALL_STORES
    )
    yoy: StorePeriodKpis | None = Field(
        description="The same months a year earlier, all stores trading then. " + ALL_STORES
    )


class TradeAreaSummary(BaseModel):
    """One profile with store data in the window."""

    trade_area_profile: str
    store_count: int = Field(description="The profile's stores open on the window's last day.")
    total_sales: float
    avg_sales_per_store: float = Field(
        description="Each day's sales divided by the profile's stores that traded that day, "
        "summed over the window: sales per store when stores open part-way through."
    )
    exception_count: int


class DashboardOut(BaseModel):
    window: DateWindow | None
    totals: DashboardTotals
    severity_counts: SeverityCounts
    daily_trend: list[DailyPoint]
    top_stores: list[TopStore]
    periods: StorePeriods | None
    trade_areas: list[TradeAreaSummary]
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut


# --- stores ----------------------------------------------------------------

class StoreIndexEntry(BaseModel):
    store_id: int
    store_name: str
    trade_area_profile: str
    total_sales: float
    total_transactions: int
    exception_count: int
    severity_counts: SeverityCounts
    street: str | None = Field(description="Street name, without a house number.")
    subdivision: str | None = Field(description="Subdivision or neighbourhood.")
    city: str | None
    zip: str | None = Field(description="5-character zero-padded string.")
    region: str | None = Field(description="The chain's region for the store.")
    open_date: date = Field(description="First day the store trades.")
    close_date: date | None = Field(
        description="First day the store no longer trades; null while it trades."
    )
    is_open: bool = Field(
        description="The store trades on the window's last date. Stores that open after it are "
        "not listed."
    )


class StoresOut(BaseModel):
    window: DateWindow | None
    stores: list[StoreIndexEntry]
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut


class StoreTotals(BaseModel):
    total_sales: float
    total_transactions: int
    avg_labor_cost_pct: float | None


class YoyPoint(BaseModel):
    date: date
    total_sales: float
    prior_year_total_sales: float | None


class StoreDepartmentShare(BaseModel):
    department_id: int
    net_sales: float
    revenue_share: float


class StoreDetailOut(BaseModel):
    store: StoreDimensionOut
    current_year: int | None
    prior_year: int | None
    current_year_window: DateWindow | None
    totals: StoreTotals
    exception_count: int
    yoy_trend: list[YoyPoint]
    departments: list[StoreDepartmentShare]
    deduplication: Deduplication
    anomalies: list[AnomalyFlagOut]
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut


# --- departments -----------------------------------------------------------

class DepartmentIndexEntry(BaseModel):
    department_id: int
    net_sales: float
    transactions: int
    units_sold: int
    store_count: int
    gross_margin_pct: float | None
    revenue_share: float


class DepartmentsOut(BaseModel):
    window: DateWindow | None
    departments: list[DepartmentIndexEntry]
    deduplication: Deduplication
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut


class DepartmentTotals(BaseModel):
    net_sales: float
    transactions: int
    units_sold: int
    gross_margin_pct: float | None
    avg_daily_sales: float
    revenue_share: float
    store_count: int
    total_stores: int = Field(
        description="Stores with department rows in the data window: the stores that traded."
    )


class DepartmentPeriodKpis(BaseModel):
    start: date
    end: date
    net_sales: float
    transactions: int
    avg_daily_sales: float
    revenue_share: float


class DepartmentPeriods(BaseModel):
    __doc__ = "The department across the chain. " + ALL_STORES

    recent: DepartmentPeriodKpis
    pop: DepartmentPeriodKpis | None = Field(
        description="The three months before recent, all stores trading then. " + ALL_STORES
    )
    yoy: DepartmentPeriodKpis | None = Field(
        description="The same months a year earlier, all stores trading then. " + ALL_STORES
    )


class DepartmentStoreEntry(BaseModel):
    store_id: int
    store_name: str
    trade_area_profile: str
    net_sales: float
    transactions: int


class DepartmentDailyPoint(BaseModel):
    date: date
    net_sales: float


class DepartmentDetailOut(BaseModel):
    department_id: int
    window: DateWindow
    data_window: DateWindow
    totals: DepartmentTotals
    periods: DepartmentPeriods | None
    by_store: list[DepartmentStoreEntry]
    daily_trend: list[DepartmentDailyPoint]
    deduplication: Deduplication
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut


# --- exceptions ------------------------------------------------------------

class ExceptionRowOut(AnomalyFlagOut):
    store_name: str | None


class ExceptionsOut(BaseModel):
    window: DateWindow | None
    total: int
    returned: int
    truncated: bool
    severity_counts: SeverityCounts
    rule_ids: list[str]
    store_ids: list[int]
    store_days: int | None = Field(
        description="Store-days traded (store rows, every store) from window.start to "
        "window.end: the denominator of a flag rate. Null when there is no window."
    )
    items: list[ExceptionRowOut]
    served_from: ServedFrom = SERVED_FROM
    data_through: date | None = DATA_THROUGH
    freshness: FreshnessOut
