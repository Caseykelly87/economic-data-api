"""The API's read models must match the pinned copy of the ETL's schema.

The ETL owns the landing tables through its migrations. When it changes
a column, the pinned file is updated from its schema document and this
test shows which declaration in app/models/grocery.py has to follow.
"""
import json
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.grocery import grocery_metadata

PINNED = json.loads(
    (Path(__file__).parent / "contracts" / "grocery_schema.json").read_text(encoding="utf-8")
)["tables"]

# How the Postgres dialect spells each type, mapped to the names
# information_schema.columns.data_type uses (the names in the pinned file).
_TYPE_NAMES = {
    "DATE": "date",
    "INTEGER": "integer",
    "BIGINT": "bigint",
    "DOUBLE PRECISION": "double precision",
    "TEXT": "text",
    "TIMESTAMP WITH TIME ZONE": "timestamp with time zone",
}


def _declared(table_key: str) -> list[list[object]]:
    table = grocery_metadata.tables[table_key]
    dialect = postgresql.dialect()
    return [
        [col.name, _TYPE_NAMES[col.type.compile(dialect=dialect)], bool(col.nullable)]
        for col in table.columns
    ]


def test_every_pinned_table_is_declared_and_nothing_else():
    assert set(grocery_metadata.tables) == set(PINNED)


@pytest.mark.parametrize("table_key", sorted(PINNED))
def test_columns_types_nullability_and_order_match(table_key):
    assert _declared(table_key) == PINNED[table_key]


def test_drift_is_detected():
    """A renamed column must fail the comparison, not pass silently."""
    drifted = [list(c) for c in PINNED["grocery.store_daily_metrics"]]
    drifted[2][0] = "net_sales"
    assert _declared("grocery.store_daily_metrics") != drifted
