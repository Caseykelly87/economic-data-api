"""Load the bundled grocery files into the landing tables, the way the
ETL's database sink writes them.

The schema comes from the API's read models (app/models/grocery.py),
which tests/test_grocery_read_models.py holds to the ETL's pinned
schema. Rows keep the files' order; ``line_no`` is each row's 0-based
position within its date and ``load_id`` is the run that wrote it, as
the database contract defines. dim_stores gets text zip and county_fips
(zero padded) and a date open_date.
"""
from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import Table, delete, insert, text
from sqlalchemy.engine import Connection, Engine

from app.models.grocery import (
    MART_TABLES,
    anomaly_flags,
    department_daily_metrics,
    dim_stores,
    grocery_metadata,
    mart_builds,
    pipeline_runs,
    store_daily_metrics,
)

FIXTURES = Path(__file__).resolve().parents[2] / "app" / "fixtures"
MART_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "marts"
# The chain the bundled files hold, as the ETL records it on the run.
FIXTURE_CHAIN = json.loads((MART_FIXTURES / "manifest.json").read_text(encoding="utf-8"))[
    "chain_id"
]

# The serving marts, each with a row in marts.mart_builds after its build.
SERVING_MARTS = ("dashboard_summary", "store_summary", "department_summary", "exception_list")

DAILY_TABLES = {
    "store_daily_metrics": store_daily_metrics,
    "department_daily_metrics": department_daily_metrics,
    "anomaly_flags": anomaly_flags,
}


# The ETL's migrations create these; the marts come from dbt and are
# loaded from the captured copies by load_marts.
TABLES = [store_daily_metrics, department_daily_metrics, anomaly_flags, dim_stores, pipeline_runs]


def create_schema(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS grocery"))
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS ops"))
    grocery_metadata.create_all(engine, tables=TABLES)


def drop_schema(engine: Engine) -> None:
    grocery_metadata.drop_all(engine, tables=[*TABLES, *MART_TABLES, mart_builds])


def truncate(engine: Engine) -> None:
    tables = ", ".join(f"{t.schema}.{t.name}" for t in TABLES)
    with engine.begin() as conn:
        # CASCADE: the ETL's own schema has more tables referencing the run log.
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


def with_line_numbers(df: pd.DataFrame, load_id: int) -> pd.DataFrame:
    """Add line_no (position within the date, in file order) and load_id."""
    out = df.reset_index(drop=True).copy()
    out["line_no"] = out.groupby("date", sort=False).cumcount().astype(int)
    out["load_id"] = load_id
    return out


def _csv_value(value: Any) -> Any:
    """A value as COPY's CSV reads it back: NaN and None as NULL (empty),
    numpy scalars as Python ones, floats in their shortest exact form."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    if hasattr(value, "item"):
        return _csv_value(value.item())
    return repr(value) if isinstance(value, float) else value


def copy_rows(conn: Connection, table: Table, rows: Iterable[Sequence[Any]]) -> int:
    """Write rows (values in the table's column order) with COPY, in the
    connection's transaction. One round trip instead of one insert per
    row, which made reloading the bundled data the slowest part of the
    database tests."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    count = 0
    for row in rows:
        writer.writerow([_csv_value(v) for v in row])
        count += 1
    buffer.seek(0)
    columns = ", ".join(c.name for c in table.columns)
    cursor = conn.connection.driver_connection.cursor()
    try:
        cursor.copy_expert(
            f"COPY {table.schema}.{table.name} ({columns}) FROM STDIN WITH (FORMAT csv)", buffer
        )
    finally:
        cursor.close()
    return count


def _rows(df: pd.DataFrame) -> list[dict[str, Any]]:
    records = df.to_dict(orient="records")
    return [{k: (v.item() if hasattr(v, "item") else v) for k, v in r.items()} for r in records]


def insert_daily(conn: Connection, name: str, df: pd.DataFrame, load_id: int) -> int:
    """Replace the dates present in ``df`` for one daily table, as the
    sink does: delete those dates, insert the rows."""
    table = DAILY_TABLES[name]
    if df.empty:
        return 0
    dates = sorted(set(df["date"]))
    conn.execute(delete(table).where(table.c.date.in_(dates)))
    rows = with_line_numbers(df, load_id).loc[:, [c.name for c in table.columns]]
    return copy_rows(conn, table, rows.itertuples(index=False, name=None))


def _present(value: Any) -> bool:
    return value is not None and value == value


def insert_dim_stores(conn: Connection, df: pd.DataFrame | None = None) -> None:
    """Replace grocery.dim_stores with the bundled store dimension (or
    ``df``): ZIP and county as zero-padded text, dates as dates, missing
    values as NULL."""
    df = pd.read_parquet(FIXTURES / "dim_stores.parquet") if df is None else df.copy()
    df = df.astype(object)
    for column in ("zip", "county_fips"):
        df[column] = df[column].map(lambda v: f"{int(v):05d}" if _present(v) else None)
    for column in ("open_date", "close_date"):
        df[column] = df[column].map(
            lambda v: date.fromisoformat(str(v)) if _present(v) else None
        )
    for column in df.columns:
        df[column] = df[column].map(lambda v: v if _present(v) else None)
    conn.execute(delete(dim_stores))
    conn.execute(insert(dim_stores), _rows(df))


def record_run(
    conn: Connection,
    *,
    status: str = "succeeded",
    date_from: date | None = None,
    date_to: date | None = None,
    finished: bool = True,
    macro_status: str | None = "skipped",
    chain_id: str | None = None,
) -> int:
    now = datetime.now(UTC)
    result = conn.execute(
        insert(pipeline_runs)
        .values(
            started_at=now,
            finished_at=now if finished else None,
            status=status,
            business_date_from=date_from,
            business_date_to=date_to,
            macro_status=macro_status,
            chain_id=chain_id,
        )
        .returning(pipeline_runs.c.run_id)
    )
    return int(result.scalar_one())


def load_canonical(engine: Engine, *, marts: bool = True) -> int:
    """Truncate everything and load the four bundled files as one run,
    then (with ``marts``) the marts dbt builds from them. Returns the
    run id."""
    truncate(engine)
    with engine.begin() as conn:
        run_id = record_run(
            conn, date_from=date(2024, 1, 1), date_to=date(2025, 12, 31), chain_id=FIXTURE_CHAIN
        )
        for name in DAILY_TABLES:
            df = pd.read_parquet(FIXTURES / f"{name}.parquet")
            insert_daily(conn, name, df, run_id)
        insert_dim_stores(conn)
    if marts:
        load_marts(engine, run_id)
    return run_id


def load_marts(engine: Engine, run_id: int) -> None:
    """Create the marts the summaries read and fill them with the ETL's
    build of the frozen window (tests/fixtures/marts, captured by
    scripts/capture_mart_fixtures.py), as if dbt had built them after
    run ``run_id`` loaded the bundled files, each serving mart with its
    row in marts.mart_builds."""
    import pyarrow.parquet as pq

    drop_marts(engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS marts"))
    grocery_metadata.create_all(engine, tables=list(MART_TABLES))
    with engine.begin() as conn:
        for table in MART_TABLES:
            rows = pq.read_table(MART_FIXTURES / f"{table.name}.parquet").to_pylist()
            # The captured marts reflect the canonical load; here that is run_id.
            for column in ("load_id", "source_load_id"):
                if column in table.c:
                    rows = [{**r, column: run_id} for r in rows]
            copy_rows(conn, table, ([r[c.name] for c in table.columns] for r in rows))
    grocery_metadata.create_all(engine, tables=[mart_builds])
    record_builds(engine, run_id, *SERVING_MARTS)


def record_builds(engine: Engine, run_id: int | None, *marts: str) -> None:
    """What each named mart's build writes to marts.mart_builds: the
    landing load it reflects, upserted."""
    with engine.begin() as conn:
        for mart in marts:
            conn.execute(delete(mart_builds).where(mart_builds.c.mart_name == mart))
            conn.execute(
                insert(mart_builds).values(
                    mart_name=mart, source_load_id=run_id, built_at=datetime.now(UTC)
                )
            )


def drop_marts(engine: Engine) -> None:
    grocery_metadata.drop_all(engine, tables=[*MART_TABLES, mart_builds])
