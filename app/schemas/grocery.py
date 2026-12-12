from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

RowServedFrom = Literal["landing", "fixture"]

ROW_SERVED_FROM = Field(
    description="What answered: 'landing' (the database's landing tables) or 'fixture' "
    "(the bundled files, or live files when no database is configured)."
)
DATA_THROUGH = Field(
    description="Latest date in the store daily metrics of the source that answered; null "
    "when it has no rows. A range past this date has no rows in this response because the "
    "source ends here."
)


class ServiceUnavailableOut(BaseModel):
    """The 503 body when a configured database is not serving and the
    request reaches past the bundled files, or the database is busy."""

    detail: str
    reason: Literal["unreachable", "error", "empty", "busy"] = Field(
        description="'unreachable': no connection; 'error': the database answered with an "
        "error; 'empty': it has no grocery rows; 'busy': it is starting up, full or slow."
    )
    data_through: date | None = Field(
        description="Last date the bundled files cover; null when they cannot be read."
    )

# ---------------------------------------------------------------------------
# store_daily_metrics rows
# ---------------------------------------------------------------------------

class StoreMetricOut(BaseModel):
    date: date
    store_id: int
    total_sales: float
    transaction_count: int
    avg_basket_size: float | None
    labor_cost_pct: float | None

    model_config = {"from_attributes": True}


class PaginatedStoreMetricsOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[StoreMetricOut]
    served_from: RowServedFrom = ROW_SERVED_FROM
    data_through: date | None = DATA_THROUGH


# ---------------------------------------------------------------------------
# department_daily_metrics rows
# ---------------------------------------------------------------------------

class DepartmentMetricOut(BaseModel):
    date: date
    store_id: int
    department_id: int
    net_sales: float
    transactions: int
    units_sold: int
    gross_margin_pct: float

    model_config = {"from_attributes": True}


class PaginatedDepartmentMetricsOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[DepartmentMetricOut]
    served_from: RowServedFrom = ROW_SERVED_FROM
    data_through: date | None = DATA_THROUGH


# ---------------------------------------------------------------------------
# dim_stores rows
# ---------------------------------------------------------------------------

class StoreDimensionOut(BaseModel):
    """One store of the chain. The fields up to region are the ETL's
    store dimension columns, in its order; address is kept for clients
    written before street existed. Location fields are null for a chain
    without places."""

    store_id: int
    store_name: str
    street: str | None = Field(description="Street name, without a house number.")
    subdivision: str | None = Field(description="Subdivision or neighbourhood.")
    city: str | None
    zip: str | None = Field(description="5-character zero-padded string.")
    county_fips: str | None = Field(description="5-character zero-padded string.")
    trade_area_profile: str
    sqft: int
    open_date: date = Field(description="First day the store trades.")
    base_daily_revenue: float
    close_date: date | None = Field(
        description="First day the store no longer trades; null while it trades."
    )
    region: str | None = Field(description="The chain's region for the store.")
    address: str | None = Field(
        description="The street, as street gives it. Kept for clients written before street "
        "existed; a database the ETL has not migrated to street yet serves its earlier address "
        "here and null in street."
    )
    is_open: bool = Field(
        description="The store trades on the last date of the store data: it has no close_date "
        "or closes after that date. A store that opens after that date is not served at all."
    )

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# anomaly_flags rows
# ---------------------------------------------------------------------------

class AnomalyFlagOut(BaseModel):
    date: date
    store_id: int
    rule_id: str
    actual_value: float
    expected_low: float
    expected_high: float
    distance_from_band: float
    severity_score: float
    severity_level: str

    model_config = {"from_attributes": True}


class PaginatedAnomaliesOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[AnomalyFlagOut]
    served_from: RowServedFrom = ROW_SERVED_FROM
    data_through: date | None = DATA_THROUGH


# ---------------------------------------------------------------------------
# /dashboard-summary
# ---------------------------------------------------------------------------

class StoreRevenueRank(BaseModel):
    store_id: int
    total_sales: float


class SeverityCount(BaseModel):
    severity_level: str
    count: int


class DailySalesPoint(BaseModel):
    date: date
    total_sales: float
    transaction_count: int


class DashboardSummaryOut(BaseModel):
    start_date: date
    end_date: date
    total_sales: float
    total_transactions: int
    average_labor_cost_pct: float | None
    top_stores_by_revenue: list[StoreRevenueRank]
    exception_count_by_severity: list[SeverityCount]
    daily_sales_trend: list[DailySalesPoint]
    served_from: RowServedFrom = ROW_SERVED_FROM
    data_through: date | None = DATA_THROUGH
