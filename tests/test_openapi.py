"""The committed openapi.json is the app's OpenAPI document.

Clients generate their types from the committed file, so a change to a
response model that is not followed by ``python
scripts/export_openapi.py`` fails here.
"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "export_openapi", ROOT / "scripts" / "export_openapi.py"
)
assert SPEC is not None and SPEC.loader is not None
export_openapi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(export_openapi)


def test_the_committed_document_matches_the_app():
    committed = (ROOT / "openapi.json").read_text(encoding="utf-8")
    assert committed == export_openapi.render(export_openapi.build()), (
        "openapi.json is out of date: run python scripts/export_openapi.py"
    )


def test_the_check_fails_on_a_stale_document(tmp_path, monkeypatch, capsys):
    stale = tmp_path / "openapi.json"
    stale.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(export_openapi, "DOCUMENT", stale)
    assert export_openapi.main(["--check"]) == 1
    assert "does not match" in capsys.readouterr().err


def _schema_of(document, path, status="200"):
    response = document["paths"][path]["get"]["responses"][status]
    return response["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]


def test_every_summary_response_is_a_named_schema_with_served_from():
    document = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    schemas = document["components"]["schemas"]
    summary_paths = [p for p in document["paths"] if p.startswith("/summary/")]
    assert len(summary_paths) == len(set(summary_paths)) > 0
    for path in summary_paths:
        name = _schema_of(document, path)
        assert "served_from" in schemas[name]["required"], path
    assert _schema_of(document, "/health") == _schema_of(document, "/health", "503") == "HealthOut"
    assert "served_from" in schemas["GroceryHealth"]["properties"]


def test_summary_schemas_have_no_untyped_objects():
    document = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    schemas = document["components"]["schemas"]
    summary = {"DashboardOut", "StoresOut", "StoreDetailOut", "DepartmentsOut",
               "DepartmentDetailOut", "ExceptionsOut", "FreshnessOut", "HealthOut"}
    seen: set[str] = set()

    def visit(node, where):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[1]
                if name not in seen:
                    seen.add(name)
                    visit(schemas[name], name)
                return
            if node.get("type") == "object":
                assert "properties" in node or isinstance(
                    node.get("additionalProperties"), dict
                ), f"untyped object in {where}"
            for value in node.values():
                visit(value, where)
        elif isinstance(node, list):
            for value in node:
                visit(value, where)

    for name in summary:
        visit({"$ref": f"#/components/schemas/{name}"}, name)
    assert summary <= seen
