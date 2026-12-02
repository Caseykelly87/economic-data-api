"""The API's read models must match the ETL's schema document.

The ETL owns the grocery tables through its migrations and publishes
their columns in a schema document. A verbatim copy is pinned in
tests/contracts/etl_database_schema.md. When the ETL changes a table,
the copy is replaced and this test shows which declaration in
app/models/grocery.py has to follow.
"""
import re
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.grocery import grocery_metadata

DOC = (Path(__file__).parent / "contracts" / "etl_database_schema.md").read_text(
    encoding="utf-8"
)

# The document's type names, mapped to the Postgres dialect's spelling.
_DOC_TYPES = {
    "date": "DATE",
    "integer": "INTEGER",
    "bigint": "BIGINT",
    "bigserial": "BIGINT",
    "double precision": "DOUBLE PRECISION",
    "text": "TEXT",
    "timestamptz": "TIMESTAMP WITH TIME ZONE",
}
_COLUMN = re.compile(r"`([a-z_]+) (bigserial|bigint|integer|double precision|timestamptz|date|text)"
                     r"( not null)?`")
_TABLE_ROW = re.compile(r"^\| `((?:grocery|ops)\.[a-z_]+)` \| (.*?) \| (.*?) \|$", re.M)


def _landing_tables() -> dict[str, list[tuple[str, str, bool]]]:
    """Columns of the landing tables and the run log: (name, type, nullable)."""
    tables: dict[str, list[tuple[str, str, bool]]] = {}
    for name, columns, keys in _TABLE_ROW.findall(DOC):
        primary = set(re.findall(r"PK `([a-z_]+)`", keys))
        if name == "ops.pipeline_runs":
            primary.add("run_id")
        tables[name] = [
            (col, _DOC_TYPES[typ], not (notnull or col in primary))
            for col, typ, notnull in _COLUMN.findall(columns)
        ]
    return tables


def _mart(name: str) -> list[tuple[str, str]]:
    """Columns of one mart table: (name, type), in document order."""
    section = DOC.split(f"`{name}`:", 1)[1].split("\n\n", 2)[1]
    columns: list[tuple[str, str]] = []
    for line in section.splitlines()[2:]:
        cells = [c.strip() for c in line.strip("|").split("|")]
        for col in re.findall(r"`([a-z_]+)`", cells[0]):
            columns.append((col, _DOC_TYPES[cells[1]]))
    return columns


DIALECT = postgresql.dialect()


def _declared(key: str, with_nullable: bool = True) -> list[tuple]:
    table = grocery_metadata.tables[key]
    return [
        (c.name, c.type.compile(dialect=DIALECT), bool(c.nullable))
        if with_nullable
        else (c.name, c.type.compile(dialect=DIALECT))
        for c in table.columns
    ]


LANDING = _landing_tables()


def test_the_document_was_parsed():
    assert {"grocery.store_daily_metrics", "ops.pipeline_runs"} <= set(LANDING)
    assert len(LANDING["grocery.department_daily_metrics"]) == 9


@pytest.mark.parametrize(
    "key",
    [
        "grocery.store_daily_metrics",
        "grocery.department_daily_metrics",
        "grocery.anomaly_flags",
        "grocery.dim_stores",
        "ops.pipeline_runs",
    ],
)
def test_landing_columns_types_nullability_and_order_match(key):
    assert _declared(key) == LANDING[key]


def test_department_summary_mart_matches():
    assert _declared("marts.department_summary", with_nullable=False) == _mart(
        "marts.department_summary"
    )


def test_every_declared_table_is_in_the_document():
    documented = set(LANDING) | {"marts.department_summary"}
    assert set(grocery_metadata.tables) <= documented


def test_drift_is_detected():
    """A renamed column must fail the comparison, not pass silently."""
    drifted = list(LANDING["grocery.store_daily_metrics"])
    drifted[2] = ("net_sales", *drifted[2][1:])
    assert _declared("grocery.store_daily_metrics") != drifted
