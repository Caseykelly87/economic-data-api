"""The API deploys before the ETL's first load and build on the new
schema, so it must serve a database the ETL left at revision 0004 with
marts of the earlier release: grocery.dim_stores with ``address`` (a
street with a house number) and no street, subdivision, close_date or
region; ops.pipeline_runs without chain_id; no marts.mart_builds, and
source_load_id on every row of exception_list; store_summary,
dim_store and dashboard_summary in their earlier shape.

Nothing may switch to the files. Summaries whose mart is of the earlier
shape come from the landing tables; the department and exception marts,
whose columns the API reads are unchanged, are still served from the
mart by the per-row currency rule.
"""
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.schemas.health import HealthOut
from app.services import response_cache
from tests.integration import grocery_db

# A made-up street line in the earlier column, as a database before 0005
# holds one.
EARLIER_ADDRESS = "100 Example St"

EARLIER_SCHEMA = [
    "ALTER TABLE grocery.dim_stores RENAME COLUMN street TO address",
    f"UPDATE grocery.dim_stores SET address = '{EARLIER_ADDRESS}'",
    "ALTER TABLE grocery.dim_stores DROP COLUMN subdivision, DROP COLUMN close_date, "
    "DROP COLUMN region",
    "ALTER TABLE ops.pipeline_runs DROP COLUMN chain_id",
    "DROP TABLE marts.mart_builds",
    "ALTER TABLE marts.exception_list ADD COLUMN source_load_id bigint",
    "UPDATE marts.exception_list SET source_load_id = (SELECT max(run_id) FROM ops.pipeline_runs)",
    "ALTER TABLE marts.store_summary RENAME COLUMN street TO address",
    "ALTER TABLE marts.store_summary DROP COLUMN subdivision, DROP COLUMN region, "
    "DROP COLUMN close_date, DROP COLUMN is_open",
    "ALTER TABLE marts.dim_store RENAME COLUMN street TO address",
    "ALTER TABLE marts.dim_store DROP COLUMN subdivision, DROP COLUMN region, "
    "DROP COLUMN close_date",
    "ALTER TABLE marts.dashboard_summary DROP COLUMN store_days",
]


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


@pytest.fixture
def earlier_schema(use_database) -> Iterator[None]:
    with use_database.begin() as conn:
        for statement in EARLIER_SCHEMA:
            conn.execute(text(statement))
    yield
    grocery_db.drop_schema(use_database)
    grocery_db.create_schema(use_database)
    grocery_db.load_canonical(use_database)


def _get(client, path) -> dict:
    resp = client.get(path)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_the_store_dimension_is_served_with_its_earlier_address(client, earlier_schema):
    stores = _get(client, "/dim-stores")
    assert stores
    for store in stores:
        assert store["address"] == EARLIER_ADDRESS
        assert (store["street"], store["subdivision"], store["region"], store["close_date"]) == (
            None, None, None, None,
        )
        assert store["city"] and store["zip"]


def test_every_summary_is_answered_from_the_database(client, earlier_schema):
    served = {
        path: _get(client, path)
        for path in ["/summary/dashboard", "/summary/stores", "/summary/stores/1",
                     "/summary/departments", "/summary/departments/1", "/summary/exceptions"]
    }
    assert {p: b["freshness"]["source"] for p, b in served.items()} == dict.fromkeys(
        served, "database"
    )
    assert {p: b["served_from"] for p, b in served.items()} == {
        "/summary/dashboard": "landing",
        "/summary/stores": "landing",
        "/summary/stores/1": "landing",
        "/summary/departments": "mart",
        "/summary/departments/1": "mart",
        "/summary/exceptions": "mart",
    }
    assert served["/summary/stores/1"]["store"]["address"] == EARLIER_ADDRESS


def test_health_reports_the_earlier_marts_without_failing(client, earlier_schema):
    body = _get(client, "/health")
    HealthOut.model_validate(body)
    grocery = body["grocery_pipeline"]
    assert (body["status"], grocery["mode"], grocery["served_from"]) == (
        "healthy", "database", "landing",
    )
    assert grocery["marts"]["department_summary"]["current"] is True
    assert grocery["marts"]["exception_list"]["current"] is True
    assert grocery["recent_runs"]


def test_pipeline_health_reads_the_earlier_run_log_and_marts(client, earlier_schema):
    from app.schemas.pipeline import PipelineHealthOut

    body = _get(client, "/health/pipeline")
    PipelineHealthOut.model_validate(body)
    assert body["source"] == "database"
    assert body["runs"] and body["runs"][0]["chain_id"] is None
    assert body["chain_id"] is None
    assert body["run_totals"]["runs"] == len(body["runs"])
    marts = {m["name"]: m for m in body["marts"]}
    assert all(m["built_at"] is None for m in marts.values())
    assert marts["exception_list"]["current"] is True
    assert all(t["rows"] is not None for t in body["tables"])
