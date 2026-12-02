"""scripts/smoke_init.sql is generated from the models; the committed
copy must be what the generator writes today."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_smoke_sql.py"


def _generator():
    spec = importlib.util.spec_from_file_location("generate_smoke_sql", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_smoke_sql_matches_the_models():
    assert _generator().main(["--check"]) == 0


def test_smoke_sql_creates_every_table_the_api_reads():
    sql = _generator().render()
    for table in (
        "raw.dim_series", "raw.fact_economic_observations", "public_analytics.mart_inflation",
        "public_analytics.mart_economic_summary", "grocery.store_daily_metrics",
        "grocery.department_daily_metrics", "grocery.anomaly_flags", "grocery.dim_stores",
        "ops.pipeline_runs",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in sql
    assert "marts." not in sql
