"""The API's copies of ETL constants must match the pinned contract.

The accepted rule_id and severity_level filter values, the response
columns, and the detection pass thresholds are copied from
economic-data-etl. tests/contracts/etl_contract.json records each value
with the ETL file and constant it came from. These tests fail when the
API drifts from that file. scripts/check_etl_contract.py covers the
other side: it compares the file with an ETL checkout, which this repo's
CI does not have.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from app.api.routes.anomalies import RuleLiteral, SeverityLiteral
from app.schemas.grocery import (
    AnomalyFlagOut,
    DepartmentMetricOut,
    StoreDimensionOut,
    StoreMetricOut,
)
from app.services import grocery, insights

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_etl_contract = _load_script("check_etl_contract")
CONTRACT_PATH = REPO_ROOT / "tests" / "contracts" / "etl_contract.json"
CONTRACT_FILE = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
CONTRACT = {name: entry["value"] for name, entry in CONTRACT_FILE["constants"].items()}
PROFILES = CONTRACT_FILE["profiles"]
FIXTURES = CONTRACT_FILE["fixtures"]


def test_rule_id_filter_accepts_exactly_the_etl_rule_ids():
    assert list(get_args(RuleLiteral)) == CONTRACT["RULE_IDS"]


def test_severity_filter_and_dashboard_levels_match_the_etl():
    assert list(get_args(SeverityLiteral)) == CONTRACT["SEVERITY_LEVELS"]
    assert list(grocery.SEVERITY_LEVELS) == CONTRACT["SEVERITY_LEVELS"]


def test_served_report_scores_the_rules_the_etl_scores():
    """The docs and the verdict name the scored rules; the bundled report
    and the ETL constant must agree on which they are."""
    report = json.loads(
        (REPO_ROOT / "app" / "fixtures" / "detection_quality.json").read_text(encoding="utf-8")
    )
    assert report["scope"]["scored_rule_ids"] == list(CONTRACT["SCORED_RULES"])
    for rule, targets in CONTRACT["SCORED_RULES"].items():
        assert report["scored_rules"][rule]["target_anomaly_types"] == targets


def test_detection_thresholds_match_the_etl():
    assert insights.CONTRACT_GLOBAL_RECALL == CONTRACT["CONTRACT_GLOBAL_RECALL"]
    assert insights.CONTRACT_FPR == CONTRACT["CONTRACT_FPR"]


@pytest.mark.parametrize(
    "model,constant",
    [
        (StoreMetricOut, "STORE_DAILY_METRICS_COLUMNS"),
        (DepartmentMetricOut, "DEPARTMENT_DAILY_METRICS_COLUMNS"),
        (AnomalyFlagOut, "ANOMALY_FLAG_COLUMNS"),
    ],
)
def test_response_fields_match_the_etl_columns(model, constant):
    assert list(model.model_fields) == CONTRACT[constant]


# Fields the store dimension serves beyond the ETL's columns: the street
# under its earlier name, for clients written before street existed, and
# whether the store still trades on the last date of the data.
STORE_DIMENSION_EXTRAS = ["address", "is_open"]


def test_store_dimension_serves_every_etl_column_in_order_then_its_extras():
    columns = CONTRACT["DIM_STORES_FULL_COLUMNS"]
    fields = list(StoreDimensionOut.model_fields)
    assert fields == [*columns, *STORE_DIMENSION_EXTRAS]


def test_trade_areas_are_ordered_as_the_etl_orders_its_profiles():
    """The landing fallback orders trade areas as the dashboard mart does:
    the ETL's profiles file's display order."""
    from app.services.summaries import TRADE_AREA_ORDER

    assert list(TRADE_AREA_ORDER) == PROFILES["value"]


def test_the_bundled_files_are_the_chain_the_contract_names():
    """The fixtures, the captured marts and the contract agree on the chain;
    the contract also pins the detection rules the bundled flags came from."""
    marts = json.loads(
        (REPO_ROOT / "tests" / "fixtures" / "marts" / "manifest.json").read_text(encoding="utf-8")
    )
    assert marts["chain_id"] == FIXTURES["chain_id"] == "knot-shore"
    assert FIXTURES["detection_rules"]["file"] == "config/chains/knot-shore/detection_rules.yaml"


# --- scripts/check_etl_contract.py ------------------------------------------

def _fake_etl(root: Path, contract: dict) -> Path:
    """Write a minimal ETL tree holding the contract's constants."""
    by_file: dict[str, list[str]] = {}
    for name, value in contract.items():
        in_evaluate = name.startswith("CONTRACT_") or name == "SCORED_RULES"
        file = "scripts/evaluate_detection.py" if in_evaluate else "src/schemas.py"
        if isinstance(value, dict):
            rendered = repr({k: tuple(v) for k, v in value.items()})
        elif isinstance(value, list):
            rendered = repr(tuple(value))
        else:
            rendered = repr(value)
        by_file.setdefault(file, []).append(f"{name} = {rendered}\n")
    for file, lines in by_file.items():
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(lines), encoding="utf-8")
    _fake_mart_contracts(root, PINNED_MARTS)
    _fake_profiles(root, PROFILES["value"])
    rules = root / FIXTURES["detection_rules"]["file"]
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_bytes(RULES_TEXT)
    return root


# Stands in for the ETL's rules file; its SHA-256 replaces the pinned one
# in the contract the fake tree is checked against.
RULES_TEXT = b"rules: []\n"


def _fake_profiles(root: Path, order: list[str]) -> None:
    """The profiles file, rows out of display order on purpose."""
    path = root / PROFILES["file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [f"{name},{rank}\n" for rank, name in enumerate(order, start=1)]
    path.write_text("trade_area_profile,display_order\n" + "".join(reversed(rows)),
                    encoding="utf-8")


PINNED_MARTS = check_etl_contract.pinned_marts(
    check_etl_contract.SCHEMA_DOC_PATH.read_text(encoding="utf-8")
)


def _fake_mart_contracts(root: Path, marts: dict) -> None:
    """Write the marts as a dbt properties file in the ETL's layout."""
    lines = ["version: 2\n", "\n", "models:\n"]
    for name, columns in marts.items():
        lines += [f"  - name: {name}\n", "    config:\n", "      contract:\n",
                  "        enforced: true\n", "    columns:\n"]
        for column, data_type in columns:
            lines += [f"      - name: {column}\n", f"        data_type: {data_type}\n",
                      "        description: A column.\n"]
    path = root / "warehouse" / "models" / "marts" / "_summaries.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")


def _run_check(etl_root: Path, rules_sha256: str | None = None) -> subprocess.CompletedProcess:
    """Run the script against ``etl_root`` with a copy of the contract whose
    pinned rules hash is the fake tree's (or ``rules_sha256``)."""
    import hashlib

    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    contract["fixtures"]["detection_rules"]["sha256"] = (
        rules_sha256 or hashlib.sha256(RULES_TEXT).hexdigest()
    )
    pinned = etl_root / "contract.json"
    pinned.write_text(json.dumps(contract), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_etl_contract.py"), str(etl_root),
         "--contract", str(pinned)],
        capture_output=True,
        text=True,
    )


def test_check_script_passes_when_etl_matches(tmp_path):
    result = _run_check(_fake_etl(tmp_path, CONTRACT))
    assert result.returncode == 0, result.stdout + result.stderr


def test_check_script_fails_and_names_the_drifted_constant(tmp_path):
    drifted = {**CONTRACT, "CONTRACT_FPR": 0.2}
    result = _run_check(_fake_etl(tmp_path, drifted))
    assert result.returncode == 1
    assert "CONTRACT_FPR" in result.stdout


def test_the_schema_document_pins_every_mart_the_api_reads():
    from app.models.grocery import MART_TABLES

    assert set(PINNED_MARTS) == {t.name for t in MART_TABLES}
    assert all(PINNED_MARTS.values())


def test_check_script_fails_and_names_a_drifted_mart_column(tmp_path):
    root = _fake_etl(tmp_path, CONTRACT)
    drifted = {**PINNED_MARTS}
    drifted["dashboard_summary"] = [
        (c, "numeric(14, 2)" if c == "total_sales" else t)
        for c, t in drifted["dashboard_summary"]
    ]
    _fake_mart_contracts(root, drifted)
    result = _run_check(root)
    assert result.returncode == 1
    assert "DRIFT  marts.dashboard_summary" in result.stdout
    assert "total_sales" in result.stdout


def test_check_script_fails_when_a_mart_has_no_contract(tmp_path):
    root = _fake_etl(tmp_path, CONTRACT)
    _fake_mart_contracts(root, {k: v for k, v in PINNED_MARTS.items() if k != "exception_list"})
    result = _run_check(root)
    assert result.returncode == 1
    assert "DRIFT  marts.exception_list: no dbt contract" in result.stdout


def test_check_script_fails_when_the_profile_order_changes(tmp_path):
    root = _fake_etl(tmp_path, CONTRACT)
    _fake_profiles(root, list(reversed(PROFILES["value"])))
    result = _run_check(root)
    assert result.returncode == 1
    assert "DRIFT  profiles" in result.stdout


def test_check_script_fails_when_the_fixture_chain_rules_change(tmp_path):
    """The bundled flags came from these rules; a refit in the ETL means
    the fixtures must be rebuilt."""
    result = _run_check(_fake_etl(tmp_path, CONTRACT), rules_sha256="0" * 64)
    assert result.returncode == 1
    assert "DRIFT  fixtures" in result.stdout
    assert FIXTURES["detection_rules"]["file"] in result.stdout
