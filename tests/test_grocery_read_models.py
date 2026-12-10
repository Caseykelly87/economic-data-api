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

from app.models.grocery import MART_TABLES, grocery_metadata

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
    "numeric(14, 2)": "NUMERIC(14, 2)",
    "boolean": "BOOLEAN",
}
_COLUMN = re.compile(r"`([a-z_]+) (bigserial|bigint|integer|double precision|timestamptz|date|text)"
                     r"( not null)?`")
_TABLE_ROW = re.compile(r"^\| `((?:grocery|ops|marts)\.[a-z_]+)` \| (.*?) \| (.*?) \|$", re.M)


def _landing_tables() -> dict[str, list[tuple[str, str, bool]]]:
    """Columns of the landing tables, the run log and the build log:
    (name, type, nullable)."""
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
        for col in re.findall(r"`([a-z_0-9]+)`", cells[0]):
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
        "marts.mart_builds",
    ],
)
def test_landing_columns_types_nullability_and_order_match(key):
    assert _declared(key) == LANDING[key]


MARTS = sorted(f"{t.schema}.{t.name}" for t in MART_TABLES)


@pytest.mark.parametrize("key", MARTS)
def test_mart_columns_types_and_order_match(key):
    assert _declared(key, with_nullable=False) == _mart(key)


def test_every_declared_table_is_in_the_document():
    documented = set(LANDING) | set(MARTS)
    assert set(grocery_metadata.tables) <= documented
    assert all(f"`{key}`:" in DOC for key in MARTS)
