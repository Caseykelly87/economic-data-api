"""The reads the grocery endpoints need, from either data source.

``FileRepository`` answers from the parquet files (live path or bundled
copy) with pandas. ``DatabaseRepository`` answers from the landing
tables with SQL: filters, ordering and pagination run in Postgres, and
the aggregates are GROUP BY queries, so a request never pulls a whole
table into the process. Both return the same Python values in the same
order; the services build responses from them without knowing which
one answered. tests/integration/test_grocery_parity.py loads the
bundled files into Postgres and holds the two to identical payloads.

Money sums and the margin-weighted sums come back as exact ``Decimal``
values from both sources (the database sums ``numeric`` casts, the files
sum the decimals the floats spell), so the summaries can round them the
way the serving marts do (app.services.exact).

Row order: store rows by (date, store_id), department rows by (date,
store_id, department_id), flags by (date, store_id, rule_id). The only
ties are exact duplicate department rows; the files keep them in
emission order (stable sort) and the database orders them by line_no,
which is that same order.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol, cast

import pandas as pd
import structlog
from sqlalchemy import Numeric, Table, func, select, text
from sqlalchemy import cast as sql_cast
from sqlalchemy.engine import Engine
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from app.models.grocery import (
    anomaly_flags,
    department_daily_metrics,
    department_summary,
    dim_stores,
    store_daily_metrics,
)
from app.services.exact import dec
from app.services.grocery_files import (
    load_anomaly_flags_df,
    load_department_metrics_df,
    load_dim_stores_df,
    load_store_metrics_df,
)

STORE_COLUMNS = (
    "date", "store_id", "total_sales", "transaction_count", "avg_basket_size", "labor_cost_pct",
)
DEPARTMENT_COLUMNS = (
    "date", "store_id", "department_id", "net_sales", "transactions", "units_sold",
    "gross_margin_pct",
)
FLAG_COLUMNS = (
    "date", "store_id", "rule_id", "actual_value", "expected_low", "expected_high",
    "distance_from_band", "severity_score", "severity_level",
)
DIM_STORE_COLUMNS = (
    "store_id", "store_name", "address", "city", "zip", "county_fips", "trade_area_profile",
    "sqft", "open_date", "base_daily_revenue",
)

STORE_ORDER = ("date", "store_id")
DEPARTMENT_ORDER = ("date", "store_id", "department_id")
FLAG_ORDER = ("date", "store_id", "rule_id")

# Grouping keys the department aggregate accepts.
DEPARTMENT_GROUPS = frozenset({"date", "store_id", "department_id"})

DAILY_COLUMNS = ("date", "total_sales", "transaction_count")
STORE_TOTAL_COLUMNS = ("store_id", "total_sales", "transaction_count")
LABOR_COLUMNS = ("date", "labor_cost_pct")
FLAG_COUNT_COLUMNS = ("date", "store_id", "rule_id", "severity_level", "n")
DEPARTMENT_SUM_COLUMNS = ("net_sales", "transactions", "units_sold", "margin_weighted", "rows")
OVERVIEW_COLUMNS = (
    "department_id", "net_sales", "transactions", "units_sold", "margin_weighted", "store_count",
)

Record = dict[str, Any]

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RowFilter:
    """Filters shared by the row reads and the aggregates. None means
    no filter on that field."""

    start_date: date | None = None
    end_date: date | None = None
    store_id: int | None = None
    department_id: int | None = None
    severity_level: str | None = None
    rule_id: str | None = None


class GroceryRepository(Protocol):
    source: str

    def store_rows(self, f: RowFilter, limit: int, offset: int) -> tuple[int, list[Record]]: ...

    def department_rows(
        self, f: RowFilter, limit: int, offset: int
    ) -> tuple[int, list[Record]]: ...

    def flag_rows(
        self, f: RowFilter, limit: int, offset: int, newest_first: bool = False
    ) -> tuple[int, list[Record]]: ...

    def dim_store_rows(self) -> list[Record]: ...

    def store_daily(self, f: RowFilter) -> pd.DataFrame: ...

    def store_totals(self, f: RowFilter) -> pd.DataFrame: ...

    def store_labor(self, f: RowFilter) -> pd.DataFrame: ...

    def flag_counts(self, f: RowFilter) -> pd.DataFrame: ...

    def department_totals(self, by: Sequence[str], f: RowFilter) -> pd.DataFrame: ...

    def department_duplicate_rows(self, f: RowFilter) -> int: ...

    def department_overview(self) -> tuple[pd.DataFrame, int]: ...

    def window(self, dataset: str) -> tuple[date | None, date | None]: ...


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _frame_filter(df: pd.DataFrame, f: RowFilter) -> pd.DataFrame:
    if f.start_date is not None:
        df = df[df["date"] >= f.start_date]
    if f.end_date is not None:
        df = df[df["date"] <= f.end_date]
    for column in ("store_id", "department_id", "severity_level", "rule_id"):
        value = getattr(f, column)
        if value is not None:
            df = df[df[column] == value]
    return df


def _python_value(value: Any) -> Any:
    """numpy scalars to plain Python, NaN to None."""
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    return value.item() if hasattr(value, "item") else value


def _records(df: pd.DataFrame, columns: Sequence[str]) -> list[Record]:
    return [
        {c: _python_value(v) for c, v in zip(columns, row, strict=True)}
        for row in df.loc[:, list(columns)].itertuples(index=False, name=None)
    ]


def _page(
    df: pd.DataFrame,
    columns: Sequence[str],
    order: Sequence[str],
    limit: int,
    offset: int,
    newest_first: bool = False,
) -> tuple[int, list[Record]]:
    total = int(len(df))
    if total == 0:
        return 0, []
    ascending = [not (newest_first and key == "date") for key in order]
    ordered = df.sort_values(list(order), ascending=ascending, kind="stable")
    return total, _records(ordered.iloc[offset : offset + limit], columns)


def _empty(columns: Sequence[str]) -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="object") for c in columns})


def _with_decimals(df: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """``df`` with the given float columns as exact decimals."""
    return df.assign(
        **{c: pd.Series([dec(v) for v in df[c]], index=df.index, dtype="object") for c in columns}
    )


class FileRepository:
    """Reads the parquet files through the cached loaders."""

    source = "file"

    def store_rows(self, f: RowFilter, limit: int, offset: int) -> tuple[int, list[Record]]:
        df = _frame_filter(load_store_metrics_df(), f)
        return _page(df, STORE_COLUMNS, STORE_ORDER, limit, offset)

    def department_rows(self, f: RowFilter, limit: int, offset: int) -> tuple[int, list[Record]]:
        df = _frame_filter(load_department_metrics_df(), f)
        return _page(df, DEPARTMENT_COLUMNS, DEPARTMENT_ORDER, limit, offset)

    def flag_rows(
        self, f: RowFilter, limit: int, offset: int, newest_first: bool = False
    ) -> tuple[int, list[Record]]:
        df = _frame_filter(load_anomaly_flags_df(), f)
        return _page(df, FLAG_COLUMNS, FLAG_ORDER, limit, offset, newest_first)

    def dim_store_rows(self) -> list[Record]:
        df = load_dim_stores_df().sort_values("store_id", kind="stable")
        return _records(df, DIM_STORE_COLUMNS)

    def store_daily(self, f: RowFilter) -> pd.DataFrame:
        df = _frame_filter(load_store_metrics_df(), f)
        if df.empty:
            return _empty(DAILY_COLUMNS)
        df = _with_decimals(df, ["total_sales"])
        out = df.groupby("date", sort=True).agg(
            total_sales=("total_sales", "sum"),
            transaction_count=("transaction_count", "sum"),
        )
        return out.reset_index().loc[:, list(DAILY_COLUMNS)]

    def store_totals(self, f: RowFilter) -> pd.DataFrame:
        df = _frame_filter(load_store_metrics_df(), f)
        if df.empty:
            return _empty(STORE_TOTAL_COLUMNS)
        df = _with_decimals(df, ["total_sales"])
        out = df.groupby("store_id", sort=True).agg(
            total_sales=("total_sales", "sum"),
            transaction_count=("transaction_count", "sum"),
        )
        return out.reset_index().loc[:, list(STORE_TOTAL_COLUMNS)]

    def store_labor(self, f: RowFilter) -> pd.DataFrame:
        df = _frame_filter(load_store_metrics_df(), f)
        ordered = df.sort_values(list(STORE_ORDER), kind="stable")
        return labor_frame(list(ordered["date"]), list(ordered["labor_cost_pct"]))

    def flag_counts(self, f: RowFilter) -> pd.DataFrame:
        df = _frame_filter(load_anomaly_flags_df(), f)
        if df.empty:
            return _empty(FLAG_COUNT_COLUMNS)
        keys = list(FLAG_COUNT_COLUMNS[:-1])
        out = df.groupby(keys, sort=True).size().rename("n").reset_index()
        return out.loc[:, list(FLAG_COUNT_COLUMNS)]

    def _deduplicated_departments(self, f: RowFilter) -> pd.DataFrame:
        df = _frame_filter(load_department_metrics_df(), f)
        return df.drop_duplicates(subset=list(DEPARTMENT_COLUMNS))

    def department_totals(self, by: Sequence[str], f: RowFilter) -> pd.DataFrame:
        _check_groups(by)
        df = self._deduplicated_departments(f)
        columns = (*by, *DEPARTMENT_SUM_COLUMNS)
        if df.empty:
            return _empty(columns)
        df = _with_decimals(df, ["net_sales", "gross_margin_pct"])
        df = df.assign(margin_weighted=df["net_sales"] * df["gross_margin_pct"])
        out = df.groupby(list(by), sort=True).agg(
            net_sales=("net_sales", "sum"),
            transactions=("transactions", "sum"),
            units_sold=("units_sold", "sum"),
            margin_weighted=("margin_weighted", "sum"),
            rows=("net_sales", "size"),
        )
        return out.reset_index().loc[:, list(columns)]

    def department_duplicate_rows(self, f: RowFilter) -> int:
        df = _frame_filter(load_department_metrics_df(), f)
        return int(df.duplicated(subset=list(DEPARTMENT_COLUMNS)).sum())

    def department_overview(self) -> tuple[pd.DataFrame, int]:
        totals = self.department_totals(["department_id"], RowFilter())
        pairs = self.department_totals(["department_id", "store_id"], RowFilter())
        return _overview(totals, pairs), self.department_duplicate_rows(RowFilter())

    def window(self, dataset: str) -> tuple[date | None, date | None]:
        loaders = {
            "store_daily_metrics": load_store_metrics_df,
            "department_daily_metrics": load_department_metrics_df,
            "anomaly_flags": load_anomaly_flags_df,
        }
        df = loaders[dataset]()
        if df.empty:
            return None, None
        return cast(date, df["date"].min()), cast(date, df["date"].max())


def _overview(totals: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    """Whole-window department totals plus the number of stores with a row."""
    if totals.empty:
        return _empty(OVERVIEW_COLUMNS)
    stores = pairs.groupby("department_id").size().rename("store_count").reset_index()
    out = totals.merge(stores, on="department_id", how="left")
    return out.loc[:, list(OVERVIEW_COLUMNS)]


def labor_frame(dates: list[Any], values: list[Any]) -> pd.DataFrame:
    """Store-day labor values in (date, store_id) order as float64, NULL
    as NaN, so both sources hand the mean the same array."""
    return pd.DataFrame(
        {
            "date": pd.Series(dates, dtype="object"),
            "labor_cost_pct": pd.Series(
                [float("nan") if v is None else float(v) for v in values], dtype="float64"
            ),
        }
    )


def labor_mean(values: pd.Series) -> float | None:
    """Mean of the store-day labor values, rounded to 6 decimals; None when
    every value is missing.

    The mean often ends in a 5 at the 7th decimal, so the rounding depends
    on the last bit of the float sum. Taking the pandas mean of the same
    float64 values in the same (date, store_id) order makes it identical
    for both sources and equal to what the file-only API returned."""
    if int(values.count()) == 0:
        return None
    return round(float(values.mean(skipna=True)), 6)


def _check_groups(by: Sequence[str]) -> None:
    unknown = set(by) - DEPARTMENT_GROUPS
    if unknown or not by:
        raise ValueError(f"unsupported department grouping: {sorted(unknown) or 'none'}")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def _conditions(table: Table, f: RowFilter) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = []
    if f.start_date is not None:
        conds.append(table.c.date >= f.start_date)
    if f.end_date is not None:
        conds.append(table.c.date <= f.end_date)
    for column in ("store_id", "department_id", "severity_level", "rule_id"):
        value = getattr(f, column)
        if value is not None:
            conds.append(table.c[column] == value)
    return conds


def _frame(rows: Sequence[Any], columns: Sequence[str]) -> pd.DataFrame:
    if not rows:
        return _empty(columns)
    return pd.DataFrame([tuple(r) for r in rows], columns=list(columns))


class DatabaseRepository:
    """Reads the landing tables. Every method opens one connection from
    the pool and runs one or two statements."""

    source = "database"

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def _page(
        self,
        table: Table,
        columns: Sequence[str],
        order: Sequence[str],
        f: RowFilter,
        limit: int,
        offset: int,
        newest_first: bool = False,
    ) -> tuple[int, list[Record]]:
        conds = _conditions(table, f)
        order_by = [
            table.c[key].desc() if newest_first and key == "date" else table.c[key]
            for key in order
        ]
        order_by.append(table.c.line_no)
        with self.engine.connect() as conn:
            total = int(conn.execute(select(func.count()).select_from(table).where(*conds))
                        .scalar_one())
            if total == 0:
                return 0, []
            stmt = (
                select(*[table.c[c] for c in columns])
                .where(*conds)
                .order_by(*order_by)
                .limit(limit)
                .offset(offset)
            )
            return total, [dict(row) for row in conn.execute(stmt).mappings()]

    def store_rows(self, f: RowFilter, limit: int, offset: int) -> tuple[int, list[Record]]:
        return self._page(store_daily_metrics, STORE_COLUMNS, STORE_ORDER, f, limit, offset)

    def department_rows(self, f: RowFilter, limit: int, offset: int) -> tuple[int, list[Record]]:
        return self._page(
            department_daily_metrics, DEPARTMENT_COLUMNS, DEPARTMENT_ORDER, f, limit, offset
        )

    def flag_rows(
        self, f: RowFilter, limit: int, offset: int, newest_first: bool = False
    ) -> tuple[int, list[Record]]:
        return self._page(
            anomaly_flags, FLAG_COLUMNS, FLAG_ORDER, f, limit, offset, newest_first
        )

    def dim_store_rows(self) -> list[Record]:
        stmt = select(*[dim_stores.c[c] for c in DIM_STORE_COLUMNS]).order_by(dim_stores.c.store_id)
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(stmt).mappings()]

    def _store_sums(self, key: str, f: RowFilter, columns: Sequence[str]) -> pd.DataFrame:
        t = store_daily_metrics
        stmt = (
            select(
                t.c[key],
                func.sum(sql_cast(t.c.total_sales, Numeric)),
                func.sum(t.c.transaction_count),
            )
            .where(*_conditions(t, f))
            .group_by(t.c[key])
            .order_by(t.c[key])
        )
        with self.engine.connect() as conn:
            return _frame(conn.execute(stmt).all(), columns)

    def store_daily(self, f: RowFilter) -> pd.DataFrame:
        return self._store_sums("date", f, DAILY_COLUMNS)

    def store_labor(self, f: RowFilter) -> pd.DataFrame:
        t = store_daily_metrics
        stmt = (
            select(t.c.date, t.c.labor_cost_pct)
            .where(*_conditions(t, f))
            .order_by(t.c.date, t.c.store_id, t.c.line_no)
        )
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return labor_frame([r[0] for r in rows], [r[1] for r in rows])

    def store_totals(self, f: RowFilter) -> pd.DataFrame:
        return self._store_sums("store_id", f, STORE_TOTAL_COLUMNS)

    def flag_counts(self, f: RowFilter) -> pd.DataFrame:
        t = anomaly_flags
        keys = [t.c[c] for c in FLAG_COUNT_COLUMNS[:-1]]
        stmt = (
            select(*keys, func.count())
            .where(*_conditions(t, f))
            .group_by(*keys)
            .order_by(*keys)
        )
        with self.engine.connect() as conn:
            return _frame(conn.execute(stmt).all(), FLAG_COUNT_COLUMNS)

    def _distinct_departments(self, f: RowFilter) -> Subquery:
        t = department_daily_metrics
        return (
            select(*[t.c[c] for c in DEPARTMENT_COLUMNS])
            .where(*_conditions(t, f))
            .distinct()
            .subquery("deduplicated")
        )

    def department_totals(self, by: Sequence[str], f: RowFilter) -> pd.DataFrame:
        _check_groups(by)
        d = self._distinct_departments(f)
        keys = [d.c[c] for c in by]
        stmt = (
            select(
                *keys,
                func.sum(sql_cast(d.c.net_sales, Numeric)),
                func.sum(d.c.transactions),
                func.sum(d.c.units_sold),
                func.sum(
                    sql_cast(d.c.net_sales, Numeric) * sql_cast(d.c.gross_margin_pct, Numeric)
                ),
                func.count(),
            )
            .group_by(*keys)
            .order_by(*keys)
        )
        with self.engine.connect() as conn:
            return _frame(conn.execute(stmt).all(), (*by, *DEPARTMENT_SUM_COLUMNS))

    def department_duplicate_rows(self, f: RowFilter) -> int:
        t = department_daily_metrics
        d = self._distinct_departments(f)
        all_rows = select(func.count()).select_from(t).where(*_conditions(t, f)).scalar_subquery()
        distinct_rows = select(func.count()).select_from(d).scalar_subquery()
        with self.engine.connect() as conn:
            return int(conn.execute(select(all_rows - distinct_rows)).scalar_one())

    def department_overview(self) -> tuple[pd.DataFrame, int]:
        """From marts.department_summary when it exists and covers the
        landing tables' latest date; otherwise computed from the landing
        tables. The mart is an optimisation: dbt may not have run yet,
        or may have failed after a load."""
        mart = self._current_department_mart()
        if mart is not None:
            return mart
        totals = self.department_totals(["department_id"], RowFilter())
        pairs = self.department_totals(["department_id", "store_id"], RowFilter())
        return _overview(totals, pairs), self.department_duplicate_rows(RowFilter())

    def _current_department_mart(self) -> tuple[pd.DataFrame, int] | None:
        """The mart's figures, or None to compute them from the landing
        tables. A mart the role cannot read (dbt rebuilt it without
        default privileges) or one dropped between the check and the read
        raises ProgrammingError; that affects this aggregate only, so it
        is answered from the landing tables instead of failing the
        request or switching the service to the files."""
        try:
            return self._read_department_mart()
        except ProgrammingError as exc:
            logger.warning(
                "department_mart_unreadable",
                error_type=type(exc.orig).__name__,
                pgcode=getattr(exc.orig, "pgcode", None),
            )
            return None

    def _read_department_mart(self) -> tuple[pd.DataFrame, int] | None:
        m = department_summary
        whole = m.c.period_grain == "window"
        with self.engine.connect() as conn:
            exists = conn.execute(
                text("SELECT to_regclass('marts.department_summary') IS NOT NULL")
            ).scalar_one()
            if not exists:
                return None
            mart_end = conn.execute(select(func.max(m.c.period_end)).where(whole)).scalar_one()
            landing_end = conn.execute(
                select(func.max(department_daily_metrics.c.date))
            ).scalar_one()
            if mart_end is None or mart_end != landing_end:
                logger.info("department_mart_not_current")
                return None
            rows = conn.execute(
                select(
                    m.c.department_id,
                    m.c.net_sales,
                    m.c.transactions,
                    m.c.units_sold,
                    m.c.gross_margin_dollars,
                    m.c.store_count,
                    m.c.exact_duplicate_rows_dropped,
                )
                .where(whole)
                .order_by(m.c.department_id)
            ).all()
        frame = _frame([r[:6] for r in rows], OVERVIEW_COLUMNS)
        return frame, int(sum(r[6] or 0 for r in rows))

    def window(self, dataset: str) -> tuple[date | None, date | None]:
        tables = {
            "store_daily_metrics": store_daily_metrics,
            "department_daily_metrics": department_daily_metrics,
            "anomaly_flags": anomaly_flags,
        }
        t = tables[dataset]
        with self.engine.connect() as conn:
            first, last = conn.execute(select(func.min(t.c.date), func.max(t.c.date))).one()
        return first, last
