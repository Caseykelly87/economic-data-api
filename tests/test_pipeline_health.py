"""GET /health/pipeline without a database: the bundled files have no
run log, so the lists are empty and the answer says why."""
from app.schemas.pipeline import PipelineHealthOut


def test_the_files_answer_with_empty_lists_and_the_reason(client):
    resp = client.get("/health/pipeline")
    assert resp.status_code == 200
    body = resp.json()
    PipelineHealthOut.model_validate(body)
    assert (body["source"], body["reason"]) == ("fixture", "not_configured")
    lists = (body["runs"], body["run_totals"], body["marts"], body["tables"])
    assert lists == ([], None, None, None)
    assert (body["dbt_builds"], body["dbt_problems"]) == (None, None)
    assert body["on_target"] is None
    assert body["data_through"] is not None


def test_the_run_count_is_bounded(client):
    assert client.get("/health/pipeline?runs=0").status_code == 422
    assert client.get("/health/pipeline?runs=101").status_code == 422
    assert client.get("/health/pipeline?runs=100").status_code == 200


def test_the_answer_is_documented_with_its_503(client):
    document = client.get("/openapi.json").json()
    get = document["paths"]["/health/pipeline"]["get"]
    assert get["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/PipelineHealthOut"
    )
    assert "503" in get["responses"]
