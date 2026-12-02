"""Read models for the grocery landing tables and the pipeline run log.

The ETL owns these tables through its migrations; this module declares
the columns the API reads, in the ETL's column order, so queries are
built from typed SQLAlchemy Core tables instead of strings.
tests/test_grocery_read_models.py fails when a declaration drifts from
the pinned copy of the ETL's schema in tests/contracts/etl_database_schema.md.

The landing tables have no natural-key uniqueness: the simulation injects
exact duplicate department rows on purpose. ``line_no`` is a row's
0-based position within its date in the order the batch transform emits
rows, so ``ORDER BY date, line_no`` reproduces the canonical file order.
"""
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Double,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
)

grocery_metadata = MetaData()

store_daily_metrics = Table(
    "store_daily_metrics",
    grocery_metadata,
    Column("date", Date, nullable=False),
    Column("store_id", Integer, nullable=False),
    Column("total_sales", Double, nullable=False),
    Column("transaction_count", Integer, nullable=False),
    Column("avg_basket_size", Double),
    Column("labor_cost_pct", Double),
    Column("load_id", BigInteger, nullable=False),
    Column("line_no", Integer, nullable=False),
    Index("ix_store_daily_metrics_date", "date"),
    Index("ix_store_daily_metrics_store_date", "store_id", "date"),
    schema="grocery",
)

department_daily_metrics = Table(
    "department_daily_metrics",
    grocery_metadata,
    Column("date", Date, nullable=False),
    Column("store_id", Integer, nullable=False),
    Column("department_id", Integer, nullable=False),
    Column("net_sales", Double, nullable=False),
    Column("transactions", Integer, nullable=False),
    Column("units_sold", Integer, nullable=False),
    Column("gross_margin_pct", Double, nullable=False),
    Column("load_id", BigInteger, nullable=False),
    Column("line_no", Integer, nullable=False),
    Index("ix_department_daily_metrics_date", "date"),
    Index("ix_department_daily_metrics_store_date", "store_id", "date"),
    schema="grocery",
)

anomaly_flags = Table(
    "anomaly_flags",
    grocery_metadata,
    Column("date", Date, nullable=False),
    Column("store_id", Integer, nullable=False),
    Column("rule_id", Text, nullable=False),
    Column("actual_value", Double, nullable=False),
    Column("expected_low", Double, nullable=False),
    Column("expected_high", Double, nullable=False),
    Column("distance_from_band", Double, nullable=False),
    Column("severity_score", Double, nullable=False),
    Column("severity_level", Text, nullable=False),
    Column("load_id", BigInteger, nullable=False),
    Column("line_no", Integer, nullable=False),
    Index("ix_anomaly_flags_date", "date"),
    Index("ix_anomaly_flags_store_date", "store_id", "date"),
    schema="grocery",
)

dim_stores = Table(
    "dim_stores",
    grocery_metadata,
    Column("store_id", Integer, primary_key=True, autoincrement=False),
    Column("store_name", Text),
    Column("address", Text),
    Column("city", Text),
    Column("zip", Text),
    Column("county_fips", Text),
    Column("trade_area_profile", Text),
    Column("sqft", Integer),
    Column("open_date", Date),
    Column("base_daily_revenue", Double),
    schema="grocery",
)

pipeline_runs = Table(
    "pipeline_runs",
    grocery_metadata,
    Column("run_id", BigInteger, primary_key=True, autoincrement=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", Text, nullable=False),
    Column("business_date_from", Date),
    Column("business_date_to", Date),
    Column("rows_store", Integer),
    Column("rows_department", Integer),
    Column("rows_flags", Integer),
    Column("macro_status", Text),
    Column("detail", Text),
    schema="ops",
)

# Built by the ETL's dbt project after each load; may not exist yet. The
# API reads only the whole-window rows and checks that they cover the
# landing tables' latest date before trusting them.
department_summary = Table(
    "department_summary",
    grocery_metadata,
    Column("period_grain", Text),
    Column("period_month", Date),
    Column("period_start", Date),
    Column("period_end", Date),
    Column("department_id", Integer),
    Column("net_sales", Double),
    Column("transactions", BigInteger),
    Column("units_sold", BigInteger),
    Column("store_count", Integer),
    Column("days_with_sales", Integer),
    Column("gross_margin_dollars", Double),
    Column("gross_margin_pct", Double),
    Column("revenue_share", Double),
    Column("exact_duplicate_rows_dropped", Integer),
    schema="marts",
)

LANDING_TABLES = (store_daily_metrics, department_daily_metrics, anomaly_flags, dim_stores)
