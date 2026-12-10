"""Capture the ETL's marts for the frozen window as test fixtures.

Usage (from the repository root, with DATABASE_URL in the environment
pointing at a database where economic-data-etl ran ``alembic upgrade
head``, loaded the frozen window of the chain the bundled files hold
(``python -m src.grocery_cli backfill --sim-output-root <knot-shore
tree> --start 2024-01-01 --end 2025-12-31``) and, in ``warehouse/``,
``python run_dbt.py build``):

    python scripts/capture_mart_fixtures.py --etl-commit <ETL commit hash>

Writes one parquet file per mart in app.models.grocery.MART_TABLES to
tests/fixtures/marts/, rows in the order of every column, and a
manifest.json with the ETL commit, the data window, and each file's
row count and SHA-256, and the chain the database holds. The
integration tests load these into the test
database, so the mart path is tested in CI without dbt. The database
must hold exactly the frozen window (2024-01-01 to 2025-12-31) and
nothing else. DATABASE_URL is read from the process environment only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
from sqlalchemy import create_engine, func, select, text  # noqa: E402

from app.core.config import normalise_database_url  # noqa: E402
from app.models.grocery import MART_TABLES, store_daily_metrics  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "marts"
FROZEN_WINDOW = (date(2024, 1, 1), date(2025, 12, 31))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--etl-commit", required=True, help="ETL commit the marts were built by")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    raw = os.environ.get("DATABASE_URL")
    if not raw:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    engine = create_engine(normalise_database_url(raw))
    with engine.connect() as conn:
        t = store_daily_metrics
        window = conn.execute(select(func.min(t.c.date), func.max(t.c.date))).one()
        if tuple(window) != FROZEN_WINDOW:
            print(f"the landing tables hold {window[0]}..{window[1]}, not the frozen window",
                  file=sys.stderr)
            return 1
        chain_id = conn.execute(text(
            "SELECT chain_id FROM ops.pipeline_runs WHERE status = 'succeeded' "
            "AND chain_id IS NOT NULL ORDER BY run_id DESC LIMIT 1"
        )).scalar()
        args.out.mkdir(parents=True, exist_ok=True)
        files = {}
        for table in MART_TABLES:
            rows = conn.execute(select(*table.c).order_by(*table.c)).all()
            frame = pd.DataFrame(
                [tuple(r) for r in rows], columns=[c.name for c in table.c], dtype=object
            )
            path = args.out / f"{table.name}.parquet"
            frame.to_parquet(path, index=False, compression="zstd")
            files[table.name] = {
                "rows": len(frame),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            print(f"{table.name}: {len(frame)} rows")
    manifest = {
        "description": "The ETL's marts for the frozen window, captured by "
        "scripts/capture_mart_fixtures.py; loaded by tests/integration/grocery_db.py.",
        "etl_commit": args.etl_commit,
        "chain_id": chain_id,
        "data_window": [d.isoformat() for d in FROZEN_WINDOW],
        "files": files,
    }
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
