"""The API's copies of ETL constants must match the pinned contract.

The accepted rule_id and severity_level filter values, the response
columns, and the detection pass thresholds are copied from
economic-data-etl. tests/contracts/etl_contract.json records each value
with the ETL file and constant it came from. These tests fail when the
API drifts from that file. scripts/check_etl_contract.py covers the
other side: it compares the file with an ETL checkout, which this repo's
CI does not have.
"""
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
CONTRACT_PATH = REPO_ROOT / "tests" / "contracts" / "etl_contract.json"
CONTRACT = {
    name: entry["value"]
    for name, entry in json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["constants"].items()
}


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
        (StoreDimensionOut, "DIM_STORES_FULL_COLUMNS"),
    ],
)
def test_response_fields_match_the_etl_columns(model, constant):
    assert list(model.model_fields) == CONTRACT[constant]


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
    return root


def _run_check(etl_root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_etl_contract.py"), str(etl_root)],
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
