"""The page summaries read from the ETL's serving marts.

Each /summary/* endpoint reads its mart with one statement. The marts
hold final figures (sums, averages, ratios, ranks and names already
worked out and rounded, tests/contracts/etl_database_schema.md section
2), so this module maps columns to response fields and does no
arithmetic.

Every statement also reads whether the mart it answers from is
current, in the same round trip. Each build of a serving mart writes
one row to ``marts.mart_builds``: the landing load the mart reflects.
Every load, of a new date or an old date again, writes store rows under
a new, higher run id, so the mart is current exactly when that row's
``source_load_id`` equals ``max(load_id)`` of
``grocery.store_daily_metrics`` (the ETL's own check, run as a subquery
joined to the mart's rows). A mart with no row has not been built by a
release that writes one and is not current. The check reads the mart's
own row, not an upstream mart's: a build can rebuild the daily marts and
stop before the serving marts (a failing test skips them).

A database the ETL has not yet built with ``marts.mart_builds`` (the
API deploys first) has no such table; the statement then fails on it
and is asked again with the earlier rule, which reads ``source_load_id``
from the mart's own rows. That costs a second statement only until the
first build of the new release.

A mart that is missing (before the first build of a release that adds
it), unreadable (no grant), of an older shape (a column missing) or not
current raises ``MartUnavailable``; the caller then answers from the
landing tables. Connection errors and timeouts are not caught here:
they follow the service's usual handling (files, or 503 when busy).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import structlog
from sqlalchemy import Table, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import ProgrammingError

from app.models.grocery import (
    dashboard_summary,
    department_summary,
    exception_list,
    store_summary,
)
from app.schemas.grocery import AnomalyFlagOut, StoreDimensionOut
from app.schemas.summaries import (
    DailyPoint,
    DashboardTotals,
    DateWindow,
    Deduplication,
    DepartmentDailyPoint,
    DepartmentIndexEntry,
    DepartmentPeriodKpis,
    DepartmentPeriods,
    DepartmentStoreEntry,
    DepartmentTotals,
    ExceptionRowOut,
    SeverityCounts,
    StoreDepartmentShare,
    StoreIndexEntry,
    StorePeriodKpis,
    StorePeriods,
    StoreTotals,
    TopStore,
    TradeAreaSummary,
    YoyPoint,
)

logger = structlog.get_logger(__name__)

Row = Mapping[str, Any]

# The dashboard's top stores by sales, from either path.
TOP_STORES = 5
FLAG_FIELDS = (
    "date", "store_id", "rule_id", "actual_value", "expected_low", "expected_high",
    "distance_from_band", "severity_score", "severity_level",
)


class MartUnavailable(Exception):
    """The mart cannot answer this request; use the landing tables."""

    def __init__(self, mart: str, reason: str) -> None:
        super().__init__(f"{mart}: {reason}")
        self.mart = mart
        self.reason = reason


class NotFound(LookupError):
    """The mart is current and has no rows for the requested id."""


# ---------------------------------------------------------------------------
# One statement per request
# ---------------------------------------------------------------------------

UNDEFINED_TABLE = "42P01"


def _built(mart: str) -> str:
    """Whether ``mart``'s row in marts.mart_builds names the landing
    tables' newest load (no row: not current, unless the landing tables
    are empty too)."""
    return f"""
    select builds.source_load_id is not distinct from landing.load_id as mart_current
    from (select max(load_id) as load_id from grocery.store_daily_metrics) as landing
    left join marts.mart_builds as builds on builds.mart_name = '{mart}'
"""


def _row_currency(mart: str, source: str) -> str:
    """The earlier rule, for a database without marts.mart_builds: the
    lowest and highest load the mart's rows reflect (the same on every
    row of a current build), the landing tables' newest load, and
    whether ``source`` (the landing table the mart's rows come from) is
    empty, which makes an empty mart current."""
    return f"""
    (select min(source_load_id) from marts.{mart}) as mart_low,
    (select max(source_load_id) from marts.{mart}) as mart_high,
    (select max(load_id) from grocery.store_daily_metrics) as landing_load_id,
    not exists (select 1 from grocery.{source}) as source_empty
"""


def _rows_current(row: Row) -> bool:
    if row["mart_low"] is None:
        return bool(row["source_empty"])
    return bool(row["mart_low"] == row["mart_high"] == row["landing_load_id"])


@dataclass(frozen=True)
class MartQuery:
    """One request's statement, with the currency read from
    marts.mart_builds (``sql``) or, without that table, from the mart's
    own rows (``by_rows``)."""

    mart: str
    sql: str
    by_rows: str


def _columns(table: Table, alias: str) -> str:
    return ", ".join(f"{alias}.{c.name}" for c in table.columns)


def _statement(table: Table, source: str, where: str, order: str) -> MartQuery:
    """The currency figures, left-joined to the mart's rows for this
    request, so a request that matches no row still gets one row back."""

    def build(currency_columns: str, currency: str) -> str:
        return f"""
select {currency_columns}, {_columns(table, "r")}
from (
    {currency}
) as currency
left join lateral (
    select * from marts.{table.name} where {where}
) as r on true
order by {order}
"""

    return MartQuery(
        mart=table.name,
        sql=build("currency.mart_current", _built(table.name)),
        by_rows=build(
            "currency.mart_low, currency.mart_high, currency.landing_load_id, "
            "currency.source_empty",
            f"select {_row_currency(table.name, source)}",
        ),
    )


def _execute(engine: Engine, sql: str, params: dict[str, Any]) -> list[Row]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _unreadable(mart: str, exc: ProgrammingError) -> MartUnavailable:
    logger.warning("mart_unreadable", mart=mart, pgcode=getattr(exc.orig, "pgcode", None),
                   error_type=type(exc.orig).__name__)
    return MartUnavailable(mart, "unreadable")


def _read(engine: Engine, query: MartQuery, params: dict[str, Any]) -> list[Row]:
    """Run one mart statement; check the mart is current."""
    try:
        rows = _execute(engine, query.sql, params)
        current = bool(rows[0]["mart_current"])
    except ProgrammingError as exc:
        if getattr(exc.orig, "pgcode", None) != UNDEFINED_TABLE:
            raise _unreadable(query.mart, exc) from None
        # marts.mart_builds (or the mart itself) does not exist yet.
        try:
            rows = _execute(engine, query.by_rows, params)
        except ProgrammingError as again:
            raise _unreadable(query.mart, again) from None
        current = _rows_current(rows[0])
    if not current:
        logger.info("mart_not_current", mart=query.mart)
        raise MartUnavailable(query.mart, "not_current")
    return rows


def _window(start: date | None, end: date | None) -> DateWindow | None:
    return None if start is None or end is None else DateWindow(start=start, end=end)


def _severity(row: Row) -> SeverityCounts:
    return SeverityCounts(
        info=int(row["info_count"]),
        warning=int(row["warning_count"]),
        critical=int(row["critical_count"]),
    )


def _int(value: Any) -> int:
    return int(value)


def _float(value: Any) -> float:
    return float(value)


def _optional(value: Any) -> float | None:
    return None if value is None else float(value)


def _section(rows: Sequence[Row], key: str, value: str) -> list[Row]:
    return [r for r in rows if r[key] == value]


# ---------------------------------------------------------------------------
# /summary/dashboard
# ---------------------------------------------------------------------------

_DASHBOARD_END = "select period_end from marts.dashboard_summary where section = 'window'"

_DASHBOARD_SQL = _statement(
    dashboard_summary,
    source="store_daily_metrics",
    where="true",
    order="r.section, r.sort_order nulls last, r.period nulls last, r.date nulls last",
)


def _store_period(row: Row) -> StorePeriodKpis:
    return StorePeriodKpis(
        start=row["period_start"],
        end=row["period_end"],
        total_sales=_float(row["total_sales"]),
        total_transactions=_int(row["total_transactions"]),
        avg_labor_cost_pct=_optional(row["avg_labor_cost_pct"]),
        exception_count=_int(row["exception_count"]),
        store_days=_int(row["store_days"]),
    )


def dashboard(engine: Engine) -> dict[str, Any]:
    rows = _read(engine, _DASHBOARD_SQL, {})
    windows = _section(rows, "section", "window")
    if not windows:
        # Only with no store rows at all, which is never database mode.
        raise MartUnavailable("dashboard_summary", "empty")
    window = windows[0]
    periods = {r["period"]: _store_period(r) for r in _section(rows, "section", "period")}
    return {
        "window": DateWindow(start=window["period_start"], end=window["period_end"]),
        "totals": DashboardTotals(
            total_sales=_float(window["total_sales"]),
            total_transactions=_int(window["total_transactions"]),
            avg_labor_cost_pct=_optional(window["avg_labor_cost_pct"]),
            exception_count=_int(window["exception_count"]),
            store_days=_int(window["store_days"]),
        ),
        "severity_counts": _severity(window),
        "daily_trend": [
            DailyPoint(
                date=r["date"],
                total_sales=_float(r["total_sales"]),
                transaction_count=_int(r["total_transactions"]),
            )
            for r in _section(rows, "section", "day")
        ],
        "top_stores": [
            TopStore(
                store_id=_int(r["store_id"]),
                store_name=r["store_name"],
                total_sales=_float(r["total_sales"]),
            )
            for r in _section(rows, "section", "store")
            if r["sort_order"] <= TOP_STORES
        ],
        "periods": None
        if not periods
        else StorePeriods(
            recent=periods["recent"], pop=periods.get("pop"), yoy=periods.get("yoy")
        ),
        "trade_areas": [
            TradeAreaSummary(
                trade_area_profile=r["trade_area_profile"],
                store_count=_int(r["store_count"]),
                total_sales=_float(r["total_sales"]),
                avg_sales_per_store=_float(r["avg_sales_per_store"]),
                exception_count=_int(r["exception_count"]),
            )
            for r in _section(rows, "section", "trade_area")
        ],
    }


# ---------------------------------------------------------------------------
# /summary/stores and /summary/stores/{store_id}
# ---------------------------------------------------------------------------

_STORE_END = (
    "select max(window_end) from marts.store_summary where section = 'store'"
)

_STORES_SQL = _statement(
    store_summary,
    source="store_daily_metrics",
    where="section = 'store'",
    order="r.store_id",
)

_STORE_SQL = _statement(
    store_summary,
    source="store_daily_metrics",
    where="store_id = :store_id",
    order="case r.section when 'store' then 0 when 'day' then 1 when 'department' then 2 "
    "else 3 end, r.date nulls last, r.department_id nulls last, r.rule_id nulls last",
)


def stores(engine: Engine) -> dict[str, Any]:
    rows = _section(_read(engine, _STORES_SQL, {}), "section", "store")
    return {
        "window": _window(rows[0]["window_start"], rows[0]["window_end"]) if rows else None,
        "stores": [
            StoreIndexEntry(
                store_id=_int(r["store_id"]),
                store_name=r["store_name"],
                trade_area_profile=r["trade_area_profile"],
                total_sales=_float(r["total_sales"]),
                total_transactions=_int(r["total_transactions"]),
                exception_count=_int(r["exception_count"]),
                severity_counts=_severity(r),
                street=r["street"],
                subdivision=r["subdivision"],
                city=r["city"],
                zip=r["zip"],
                region=r["region"],
                open_date=r["open_date"],
                close_date=r["close_date"],
                is_open=bool(r["is_open"]),
            )
            for r in rows
        ],
    }


def store(engine: Engine, store_id: int) -> dict[str, Any]:
    rows = _read(engine, _STORE_SQL, {"store_id": store_id})
    heads = _section(rows, "section", "store")
    if not heads:
        raise NotFound(f"Store {store_id} not found.")
    head = heads[0]
    anomalies = [
        AnomalyFlagOut(**{f: r[f] for f in FLAG_FIELDS}) for r in _section(rows, "section", "flag")
    ]
    return {
        "store": StoreDimensionOut(
            store_id=_int(head["store_id"]),
            store_name=head["store_name"],
            street=head["street"],
            subdivision=head["subdivision"],
            city=head["city"],
            zip=head["zip"],
            county_fips=head["county_fips"],
            trade_area_profile=head["trade_area_profile"],
            sqft=_int(head["sqft"]),
            open_date=head["open_date"],
            base_daily_revenue=_float(head["base_daily_revenue"]),
            close_date=head["close_date"],
            region=head["region"],
            address=head["street"],
            is_open=bool(head["is_open"]),
        ),
        "current_year": head["current_year"],
        "prior_year": head["prior_year"],
        "current_year_window": _window(head["year_start"], head["year_end"]),
        "totals": StoreTotals(
            total_sales=_float(head["year_total_sales"]),
            total_transactions=_int(head["year_total_transactions"]),
            avg_labor_cost_pct=_optional(head["year_avg_labor_cost_pct"]),
        ),
        "exception_count": len(anomalies),
        "yoy_trend": [
            YoyPoint(
                date=r["date"],
                total_sales=_float(r["total_sales"]),
                prior_year_total_sales=_optional(r["prior_year_total_sales"]),
            )
            for r in _section(rows, "section", "day")
        ],
        "departments": [
            StoreDepartmentShare(
                department_id=_int(r["department_id"]),
                net_sales=_float(r["net_sales"]),
                revenue_share=_float(r["revenue_share"]),
            )
            for r in _section(rows, "section", "department")
        ],
        "deduplication": Deduplication(
            exact_duplicate_rows_dropped=_int(head["year_duplicate_rows_dropped"])
        ),
        "anomalies": anomalies,
    }


# ---------------------------------------------------------------------------
# /summary/departments and /summary/departments/{department_id}
# ---------------------------------------------------------------------------

_DEPARTMENT_END = (
    "select max(data_end) from marts.department_summary where period_grain = 'window'"
)

_DEPARTMENTS_SQL = _statement(
    department_summary,
    source="department_daily_metrics",
    where="period_grain = 'window'",
    order="r.department_id",
)

_DEPARTMENT_SQL = _statement(
    department_summary,
    source="department_daily_metrics",
    where="department_id = :department_id",
    order="case r.period_grain when 'window' then 0 when 'period' then 1 when 'store' then 2 "
    "else 3 end, r.period nulls last, r.sort_order nulls last, r.date nulls last",
)


def departments(engine: Engine) -> dict[str, Any]:
    rows = _read(engine, _DEPARTMENTS_SQL, {})
    rows = _section(rows, "period_grain", "window")
    return {
        "window": _window(rows[0]["data_start"], rows[0]["data_end"]) if rows else None,
        "departments": [
            DepartmentIndexEntry(
                department_id=_int(r["department_id"]),
                net_sales=_float(r["net_sales"]),
                transactions=_int(r["transactions"]),
                units_sold=_int(r["units_sold"]),
                store_count=_int(r["store_count"]),
                gross_margin_pct=_optional(r["gross_margin_pct"]),
                revenue_share=_float(r["revenue_share"]),
            )
            for r in rows
        ],
        "deduplication": Deduplication(
            exact_duplicate_rows_dropped=sum(_int(r["exact_duplicate_rows_dropped"]) for r in rows)
        ),
    }


def _department_period(row: Row) -> DepartmentPeriodKpis:
    return DepartmentPeriodKpis(
        start=row["period_start"],
        end=row["period_end"],
        net_sales=_float(row["net_sales"]),
        transactions=_int(row["transactions"]),
        avg_daily_sales=_float(row["avg_daily_sales"]),
        revenue_share=_float(row["revenue_share"]),
    )


def department(engine: Engine, department_id: int) -> dict[str, Any]:
    rows = _read(engine, _DEPARTMENT_SQL, {"department_id": department_id})
    heads = _section(rows, "period_grain", "window")
    if not heads:
        raise NotFound(f"Department {department_id} not found.")
    head = heads[0]
    periods = {
        r["period"]: _department_period(r) for r in _section(rows, "period_grain", "period")
    }
    return {
        "department_id": department_id,
        "window": DateWindow(start=head["period_start"], end=head["period_end"]),
        "data_window": DateWindow(start=head["data_start"], end=head["data_end"]),
        "totals": DepartmentTotals(
            net_sales=_float(head["net_sales"]),
            transactions=_int(head["transactions"]),
            units_sold=_int(head["units_sold"]),
            gross_margin_pct=_optional(head["gross_margin_pct"]),
            avg_daily_sales=_float(head["avg_daily_sales"]),
            revenue_share=_float(head["revenue_share"]),
            store_count=_int(head["store_count"]),
            total_stores=_int(head["total_stores"]),
        ),
        "periods": None
        if not periods
        else DepartmentPeriods(
            recent=periods["recent"], pop=periods.get("pop"), yoy=periods.get("yoy")
        ),
        "by_store": [
            DepartmentStoreEntry(
                store_id=_int(r["store_id"]),
                store_name=r["store_name"],
                trade_area_profile=r["trade_area_profile"],
                net_sales=_float(r["net_sales"]),
                transactions=_int(r["transactions"]),
            )
            for r in _section(rows, "period_grain", "store")
        ],
        "daily_trend": [
            DepartmentDailyPoint(date=r["date"], net_sales=_float(r["net_sales"]))
            for r in _section(rows, "period_grain", "day")
        ],
        "deduplication": Deduplication(
            exact_duplicate_rows_dropped=_int(head["exact_duplicate_rows_dropped"])
        ),
    }


# ---------------------------------------------------------------------------
# /summary/exceptions
# ---------------------------------------------------------------------------

def _exceptions_sql(currency_columns: str, currency: str) -> str:
    return f"""
with matching as (
    select {_columns(exception_list, "e")}, s.store_name
    from marts.exception_list as e
    left join marts.dim_store as s on s.store_id = e.store_id
    where (cast(:start_date as date) is null or e.date >= :start_date)
      and (cast(:end_date as date) is null or e.date <= :end_date)
),
narrowed as (
    select * from matching
    where (cast(:severity as text) is null or severity_level = :severity)
      and (cast(:rule_id as text) is null or rule_id = :rule_id)
      and (cast(:store_id as bigint) is null or store_id = :store_id)
),
shown as (
    select count(*) as total from narrowed
),
facets as (
    select min(date) as window_start, max(date) as window_end,
           count(*) filter (where severity_level = 'info') as info_count,
           count(*) filter (where severity_level = 'warning') as warning_count,
           count(*) filter (where severity_level = 'critical') as critical_count,
           coalesce(array_agg(distinct rule_id order by rule_id), '{{}}') as rule_ids,
           coalesce(array_agg(distinct store_id order by store_id), '{{}}') as store_ids
    from matching
),
currency as (
    {currency}
)
select {currency_columns}, facets.*, shown.total, traded.store_days, page.date,
       page.store_id, page.rule_id, page.actual_value, page.expected_low, page.expected_high,
       page.distance_from_band, page.severity_score, page.severity_level, page.store_name
from currency
cross join facets
cross join shown
cross join lateral (
    select count(*) as store_days
    from grocery.store_daily_metrics as s
    where s.date between facets.window_start and facets.window_end
) as traded
left join lateral (
    select * from narrowed order by date desc, store_id, rule_id
    limit :limit offset :offset
) as page on true
order by page.date desc nulls last, page.store_id, page.rule_id
"""


_EXCEPTIONS_SQL = MartQuery(
    mart="exception_list",
    sql=_exceptions_sql("currency.mart_current", _built("exception_list")),
    by_rows=_exceptions_sql(
        "currency.mart_low, currency.mart_high, currency.landing_load_id, currency.source_empty",
        f"select {_row_currency('exception_list', 'anomaly_flags')}",
    ),
)


def exceptions(
    engine: Engine,
    start_date: date | None,
    end_date: date | None,
    limit: int,
    offset: int,
    *,
    severity: str | None = None,
    rule_id: str | None = None,
    store_id: int | None = None,
) -> dict[str, Any]:
    rows = _read(
        engine,
        _EXCEPTIONS_SQL,
        {
            "start_date": start_date,
            "end_date": end_date,
            "severity": severity,
            "rule_id": rule_id,
            "store_id": store_id,
            "limit": limit,
            "offset": offset,
        },
    )
    first = rows[0]
    items = [
        ExceptionRowOut(**{f: r[f] for f in FLAG_FIELDS}, store_name=r["store_name"])
        for r in rows
        if r["date"] is not None
    ]
    total = _int(first["total"])
    return {
        "window": _window(first["window_start"], first["window_end"]),
        "total": total,
        "returned": len(items),
        "truncated": offset + len(items) < total,
        "severity_counts": _severity(first),
        "rule_ids": [str(v) for v in first["rule_ids"]],
        "store_ids": [int(v) for v in first["store_ids"]],
        "store_days": None if first["window_start"] is None else _int(first["store_days"]),
        "items": items,
    }


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------

# Each serving mart: the statement for its last date (shown, not used to
# judge currency) and the landing table its rows come from.
_HEALTH: dict[str, tuple[Table, str, str]] = {
    "dashboard_summary": (dashboard_summary, _DASHBOARD_END, "store_daily_metrics"),
    "store_summary": (store_summary, _STORE_END, "store_daily_metrics"),
    "department_summary": (department_summary, _DEPARTMENT_END, "department_daily_metrics"),
    "exception_list": (
        exception_list, "select max(date) from marts.exception_list", "anomaly_flags"
    ),
}


def _has_columns(table: Table, label: str = "shape_rows") -> str:
    """A column that names every column the summaries read from
    ``table``, so a mart of an earlier shape fails here as it fails
    there."""
    return (
        f"(select count(*) from (select {_columns(table, 'm')} from marts.{table.name} as m "
        f"limit 1) as shape) as {label}"
    )


def health_columns() -> str:
    """Select-list columns that report every mart at once, for /health's
    single statement: each mart's last date, a probe of the columns the
    summaries read, and each serving mart's currency from
    marts.mart_builds. Any missing table, column or grant fails the whole
    statement; the caller then falls back to ``health``, which probes
    each mart on its own."""
    names = ", ".join(f"('{name}')" for name in _HEALTH)
    columns = [
        part
        for name, (table, end_sql, _source) in _HEALTH.items()
        for part in (f"({end_sql}) as {name}_end", _has_columns(table, f"{name}_shape"))
    ]
    columns.append(f"""(
        select json_object_agg(
            m.mart_name, b.source_load_id is not distinct from l.load_id)
        from (values {names}) as m(mart_name)
        cross join (select max(load_id) as load_id from grocery.store_daily_metrics) as l
        left join marts.mart_builds as b on b.mart_name = m.mart_name
    ) as mart_currency""")
    columns.append("(select count(*) from (select 1 from marts.dim_store limit 1) as d) "
                   "as dim_store_seen")
    return ",\n    ".join(columns)


def health_from_row(row: Row) -> dict[str, dict[str, Any]]:
    """The marts' state from a row with ``health_columns``."""
    out: dict[str, dict[str, Any]] = {
        name: {
            "readable": True,
            "current": bool(row["mart_currency"][name]),
            "data_through": row[f"{name}_end"],
        }
        for name in _HEALTH
    }
    out["dim_store"] = {"readable": True, "current": True, "data_through": None}
    return out
UNREADABLE = {"readable": False, "current": False, "data_through": None}


def _probe(engine: Engine, name: str, sql: str) -> Row | None:
    """One statement; None when the mart cannot be read."""
    try:
        rows = _execute(engine, sql, {})
    except ProgrammingError as exc:
        _unreadable(name, exc)
        return None
    return rows[0] if rows else {}


def _probe_mart(
    engine: Engine, table: Table, end_sql: str, source: str
) -> dict[str, Any]:
    """One mart's state, judged by the summaries' rule: its build row,
    or its own rows when the database has no marts.mart_builds yet. A
    mart without a column the summaries read counts as unreadable."""
    name = table.name
    built = (
        f"select ({end_sql}) as mart_end, {_has_columns(table)}, currency.mart_current "
        f"from ({_built(name)}) as currency"
    )
    try:
        row = _execute(engine, built, {})[0]
        current = bool(row["mart_current"])
    except ProgrammingError as exc:
        if getattr(exc.orig, "pgcode", None) != UNDEFINED_TABLE:
            _unreadable(name, exc)
            return UNREADABLE
        by_rows = _probe(engine, name, f"select ({end_sql}) as mart_end, "
                                       f"{_has_columns(table)}, {_row_currency(name, source)}")
        if by_rows is None:
            return UNREADABLE
        row, current = by_rows, _rows_current(by_rows)
    return {"readable": True, "current": current, "data_through": row["mart_end"]}


def health(engine: Engine) -> dict[str, dict[str, Any]]:
    """For each mart the summaries read: readable, current (judged as the
    summaries judge it, so it says whether they answer from the mart)
    and its last date. One statement per mart (two without
    marts.mart_builds), so one unreadable mart does not hide the others:
    the fallback when /health's single statement fails. Connection
    errors propagate."""
    out = {
        name: _probe_mart(engine, table, end_sql, source)
        for name, (table, end_sql, source) in _HEALTH.items()
    }
    readable = _probe(engine, "dim_store", "select 1 from marts.dim_store limit 1") is not None
    out["dim_store"] = {"readable": readable, "current": readable, "data_through": None}
    return out
