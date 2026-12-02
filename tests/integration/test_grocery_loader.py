"""The test loader follows the database contract: ORDER BY date, line_no
over the landing tables gives back the files' rows in the files' order."""
import pandas as pd
import pytest
from sqlalchemy import text

from tests.integration import grocery_db


@pytest.mark.parametrize("name", sorted(grocery_db.DAILY_TABLES))
def test_date_and_line_no_reproduce_the_file_order(grocery_engine, name):
    expected = pd.read_parquet(grocery_db.FIXTURES / f"{name}.parquet")
    columns = ", ".join(expected.columns)
    with grocery_engine.connect() as conn:
        loaded = pd.read_sql(
            text(f"SELECT {columns} FROM grocery.{name} ORDER BY date, line_no"), conn
        )
    assert len(loaded) == len(expected)
    pd.testing.assert_frame_equal(loaded, expected, check_dtype=False)


def test_every_row_carries_the_run_that_wrote_it(grocery_engine):
    with grocery_engine.connect() as conn:
        run_ids = conn.execute(text("SELECT run_id FROM ops.pipeline_runs")).scalars().all()
        load_ids = conn.execute(
            text("SELECT DISTINCT load_id FROM grocery.store_daily_metrics")
        ).scalars().all()
    assert load_ids == run_ids and len(run_ids) == 1
