"""Service layer for grocery endpoints. Reads from parquet files
configured via app.core.config.settings.resolved_*_path properties.
"""
import json
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import cast

import pandas as pd
import pyarrow.parquet as pq
import structlog

from app.core.config import GROCERY_FILES, settings
from app.core.errors import ServiceUnavailableError
from app.core.metrics import grocery_data_source_total, service_call_total
from app.schemas.grocery import (
    AnomalyFlagOut,
    DailySalesPoint,
    DashboardSummaryOut,
    DepartmentMetricOut,
    SeverityCount,
    StoreDimensionOut,
    StoreMetricOut,
    StoreRevenueRank,
)

SEVERITY_LEVELS = ("info", "warning", "critical")

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Parquet loaders
# ---------------------------------------------------------------------------
#
# Each public loader resolves its path through settings (live path or
# bundled fixture), then reads through a one-entry lru_cache keyed on the
# path plus the file's modification time and size. A new path, or a new
# file written at the same path, changes the key, so the next request
# reads the new contents without a restart and the old frame is evicted.
# Cached frames are shared across requests and must not be mutated in
# place. _clear_grocery_caches() is for tests that count disk reads.


def _file_key(path: str) -> tuple[str, int, int]:
    """(path, mtime_ns, size) for the cache key."""
    stat = os.stat(path)
    return path, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=1)
def _load_store_metrics_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_anomaly_flags_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_department_metrics_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_dim_stores_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


def _clear_grocery_caches() -> None:
    """Clear the four parquet read caches and the detection-quality JSON
    cache, so the next read hits disk."""
    _load_store_metrics_df_cached.cache_clear()
    _load_anomaly_flags_df_cached.cache_clear()
    _load_department_metrics_df_cached.cache_clear()
    _load_dim_stores_df_cached.cache_clear()
    # Imported here because services.insights imports nothing from this
    # module and only tests need the combined clear.
    from app.services.insights import _clear_detection_quality_cache
    _clear_detection_quality_cache()


def require_file(name: str) -> str:
    """Resolved path of grocery file ``name``. Raises
    ServiceUnavailableError (HTTP 503) when it does not exist; the message
    names the file but not its location."""
    path, _source = settings.grocery_file(name)
    if not Path(path).is_file():
        logger.error("grocery_file_missing", file=name, path=path)
        raise ServiceUnavailableError(f"Grocery data file {name} is not available.")
    return path


def _load(name: str, cached_reader) -> pd.DataFrame:
    path = require_file(name)
    logger.debug("loading_dataframe", file=name, path=path)
    return cached_reader(*_file_key(path))


def load_store_metrics_df() -> pd.DataFrame:
    """Read the resolved store_daily_metrics parquet into a DataFrame."""
    return _load("store_daily_metrics", _load_store_metrics_df_cached)


def load_anomaly_flags_df() -> pd.DataFrame:
    """Read the resolved anomaly_flags parquet into a DataFrame."""
    return _load("anomaly_flags", _load_anomaly_flags_df_cached)


def load_department_metrics_df() -> pd.DataFrame:
    """Read the resolved department_daily_metrics parquet into a DataFrame."""
    return _load("department_daily_metrics", _load_department_metrics_df_cached)


def load_dim_stores_df() -> pd.DataFrame:
    """Read the resolved dim_stores parquet into a DataFrame."""
    return _load("dim_stores", _load_dim_stores_df_cached)


def _is_readable(path: str) -> bool:
    """Cheap readability probe: parse the parquet footer without loading
    row data, or parse the detection-quality JSON and validate it against
    the model /insights/detection-quality serves."""
    try:
        if path.endswith(".parquet"):
            pq.read_metadata(path)
        else:
            # Imported here: services.insights imports this module.
            from app.services.insights import build_detection_quality

            build_detection_quality(json.loads(Path(path).read_text(encoding="utf-8")))
    except Exception as exc:
        logger.warning(
            "grocery_file_unreadable", path=path, error=str(exc), error_type=type(exc).__name__
        )
        return False
    return True


def probe_files() -> dict[str, dict[str, object]]:
    """For /health: each grocery file's actual source and whether it can
    be read. Paths are deliberately left out of the result."""
    report: dict[str, dict[str, object]] = {}
    for name in GROCERY_FILES:
        path, source = settings.grocery_file(name)
        readable = Path(path).is_file() and _is_readable(path)
        report[name] = {"source": source, "readable": readable}
    return report


def _filter_dates(
    df: pd.DataFrame,
    start_date: date | None,
    end_date: date | None,
) -> pd.DataFrame:
    if start_date is not None:
        df = df[df["date"] >= start_date]
    if end_date is not None:
        df = df[df["date"] <= end_date]
    return df


# ---------------------------------------------------------------------------
# /store-metrics
# ---------------------------------------------------------------------------

def get_store_metrics(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[StoreMetricOut]]:
    """Return (total, page) of store_daily_metrics rows after filters."""
    logger.info(
        "service_call_started",
        service="get_store_metrics",
        start_date=str(start_date) if start_date else None,
        end_date=str(end_date) if end_date else None,
        store_id=store_id,
        limit=limit,
        offset=offset,
    )
    service_call_total.labels(service="get_store_metrics").inc()
    grocery_data_source_total.labels(source=settings.grocery_data_source).inc()
    # The loaders return a cached DataFrame shared across requests; the
    # service must not mutate it. Take a defensive copy before filtering.
    df = load_store_metrics_df().copy()
    df = _filter_dates(df, start_date, end_date)
    if store_id is not None:
        df = df[df["store_id"] == store_id]

    total = int(len(df))
    if total == 0:
        logger.info(
            "service_call_completed",
            service="get_store_metrics",
            total=0,
            returned=0,
        )
        return 0, []

    df = df.sort_values(["date", "store_id"]).reset_index(drop=True)
    page = df.iloc[offset : offset + limit]
    items = [StoreMetricOut.model_validate(r) for r in page.to_dict(orient="records")]
    logger.info(
        "service_call_completed",
        service="get_store_metrics",
        total=total,
        returned=len(items),
    )
    return total, items


# ---------------------------------------------------------------------------
# /anomalies
# ---------------------------------------------------------------------------

def get_anomalies(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    severity_level: str | None = None,
    rule_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[AnomalyFlagOut]]:
    """Return (total, page) of anomaly_flags rows after filters."""
    logger.info(
        "service_call_started",
        service="get_anomalies",
        start_date=str(start_date) if start_date else None,
        end_date=str(end_date) if end_date else None,
        store_id=store_id,
        severity_level=severity_level,
        rule_id=rule_id,
        limit=limit,
        offset=offset,
    )
    service_call_total.labels(service="get_anomalies").inc()
    grocery_data_source_total.labels(source=settings.grocery_data_source).inc()
    df = load_anomaly_flags_df().copy()
    df = _filter_dates(df, start_date, end_date)
    if store_id is not None:
        df = df[df["store_id"] == store_id]
    if severity_level is not None:
        df = df[df["severity_level"] == severity_level]
    if rule_id is not None:
        df = df[df["rule_id"] == rule_id]

    total = int(len(df))
    if total == 0:
        logger.info(
            "service_call_completed",
            service="get_anomalies",
            total=0,
            returned=0,
        )
        return 0, []

    df = df.sort_values(["date", "store_id", "rule_id"]).reset_index(drop=True)
    page = df.iloc[offset : offset + limit]
    items = [AnomalyFlagOut.model_validate(r) for r in page.to_dict(orient="records")]
    logger.info(
        "service_call_completed",
        service="get_anomalies",
        total=total,
        returned=len(items),
    )
    return total, items


# ---------------------------------------------------------------------------
# /dashboard-summary
# ---------------------------------------------------------------------------

def get_dashboard_summary(
    *,
    start_date: date,
    end_date: date,
) -> DashboardSummaryOut:
    """Compose KPI totals, top-store rankings, severity counts, and
    daily sales trend into a single response."""
    logger.info(
        "service_call_started",
        service="get_dashboard_summary",
        start_date=str(start_date),
        end_date=str(end_date),
    )
    service_call_total.labels(service="get_dashboard_summary").inc()
    grocery_data_source_total.labels(source=settings.grocery_data_source).inc()
    metrics = load_store_metrics_df().copy()
    flags = load_anomaly_flags_df().copy()

    metrics = _filter_dates(metrics, start_date, end_date)
    flags = _filter_dates(flags, start_date, end_date)

    if metrics.empty:
        total_sales = 0.0
        total_transactions = 0
        avg_labor = None
        top_stores: list[StoreRevenueRank] = []
        trend: list[DailySalesPoint] = []
    else:
        total_sales = round(float(metrics["total_sales"].sum()), 2)
        total_transactions = int(metrics["transaction_count"].sum())
        labor_mean = metrics["labor_cost_pct"].mean(skipna=True)
        avg_labor = None if pd.isna(labor_mean) else round(float(labor_mean), 6)

        store_totals = (
            metrics.groupby("store_id")["total_sales"].sum().sort_values(ascending=False)
        )
        top_stores = [
            StoreRevenueRank(store_id=int(cast(int, sid)), total_sales=round(float(v), 2))
            for sid, v in store_totals.head(5).items()
        ]

        daily = (
            metrics.groupby("date")
            .agg(total_sales=("total_sales", "sum"),
                 transaction_count=("transaction_count", "sum"))
            .sort_index()
        )
        trend = [
            DailySalesPoint(
                date=cast(date, d),
                total_sales=round(float(row.total_sales), 2),
                transaction_count=int(row.transaction_count),
            )
            for d, row in daily.iterrows()
        ]

    severity_counts = {lvl: 0 for lvl in SEVERITY_LEVELS}
    if not flags.empty:
        observed = flags["severity_level"].value_counts().to_dict()
        for lvl, count in observed.items():
            severity_counts[lvl] = int(count)
    exception_counts = [
        SeverityCount(severity_level=lvl, count=severity_counts[lvl])
        for lvl in SEVERITY_LEVELS
    ]

    logger.info(
        "service_call_completed",
        service="get_dashboard_summary",
        total_sales=total_sales,
        total_transactions=total_transactions,
        top_store_count=len(top_stores),
        trend_points=len(trend),
    )
    return DashboardSummaryOut(
        start_date=start_date,
        end_date=end_date,
        total_sales=total_sales,
        total_transactions=total_transactions,
        average_labor_cost_pct=avg_labor,
        top_stores_by_revenue=top_stores,
        exception_count_by_severity=exception_counts,
        daily_sales_trend=trend,
    )


# ---------------------------------------------------------------------------
# /department-metrics
# ---------------------------------------------------------------------------

def get_department_metrics(
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    store_id: int | None = None,
    department_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[DepartmentMetricOut]]:
    """Return (total, page) of department_daily_metrics rows after filters."""
    logger.info(
        "service_call_started",
        service="get_department_metrics",
        start_date=str(start_date) if start_date else None,
        end_date=str(end_date) if end_date else None,
        store_id=store_id,
        department_id=department_id,
        limit=limit,
        offset=offset,
    )
    service_call_total.labels(service="get_department_metrics").inc()
    grocery_data_source_total.labels(source=settings.grocery_data_source).inc()
    df = load_department_metrics_df().copy()
    df = _filter_dates(df, start_date, end_date)
    if store_id is not None:
        df = df[df["store_id"] == store_id]
    if department_id is not None:
        df = df[df["department_id"] == department_id]

    total = int(len(df))
    if total == 0:
        logger.info(
            "service_call_completed",
            service="get_department_metrics",
            total=0,
            returned=0,
        )
        return 0, []

    df = df.sort_values(["date", "store_id", "department_id"]).reset_index(drop=True)
    page = df.iloc[offset : offset + limit]
    items = [DepartmentMetricOut.model_validate(r) for r in page.to_dict(orient="records")]
    logger.info(
        "service_call_completed",
        service="get_department_metrics",
        total=total,
        returned=len(items),
    )
    return total, items


# ---------------------------------------------------------------------------
# /dim-stores
# ---------------------------------------------------------------------------

def get_dim_stores() -> list[StoreDimensionOut]:
    """Return all 8 store dimension rows.

    Coerces zip and county_fips from the parquet's int64 storage to
    5-character zero-padded strings (api consumers see them as
    identifiers, not numbers; round-trips correctly for entries with
    leading zeros). Coerces open_date from the parquet's string
    storage to a typed date.
    """
    logger.info("service_call_started", service="get_dim_stores")
    service_call_total.labels(service="get_dim_stores").inc()
    grocery_data_source_total.labels(source=settings.grocery_data_source).inc()

    df = load_dim_stores_df().copy()
    df = df.sort_values("store_id").reset_index(drop=True)

    items: list[StoreDimensionOut] = []
    for row in df.to_dict(orient="records"):
        items.append(
            StoreDimensionOut(
                store_id=int(row["store_id"]),
                store_name=str(row["store_name"]),
                address=str(row["address"]),
                city=str(row["city"]),
                zip=f"{int(row['zip']):05d}",
                county_fips=f"{int(row['county_fips']):05d}",
                trade_area_profile=str(row["trade_area_profile"]),
                sqft=int(row["sqft"]),
                open_date=date.fromisoformat(str(row["open_date"])),
                base_daily_revenue=float(row["base_daily_revenue"]),
            )
        )

    logger.info(
        "service_call_completed",
        service="get_dim_stores",
        total=len(items),
        returned=len(items),
    )
    return items
