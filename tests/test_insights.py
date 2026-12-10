"""
Tests for GET /insights/* endpoints.

Service functions are patched so the macro-summary tests stay isolated
from the DB. The detection-quality tests exercise the real service
against the bundled detection_quality.json fixture except where the
contract-verdict math is being asserted, where the underlying loader
is mocked to inject specific recall/FPR values.
"""
import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.schemas.economic import KeyIndicator, SummaryOut
from app.services import insights as insights_svc

SVC = "app.services.economic"


def _indicator(**kwargs) -> KeyIndicator:
    defaults = dict(
        series_id="CPIAUCSL", series_name="Consumer Price Index", source="BLS",
        latest_date=date(2024, 6, 1), latest_value=3.5,
    )
    return KeyIndicator(**{**defaults, **kwargs})


# ---------------------------------------------------------------------------
# GET /insights/summary
# ---------------------------------------------------------------------------

def test_summary_returns_200(client):
    with patch(f"{SVC}.get_summary", return_value=SummaryOut(indicators=[])):
        resp = client.get("/insights/summary")
    assert resp.status_code == 200


def test_summary_has_indicators_key(client):
    with patch(f"{SVC}.get_summary", return_value=SummaryOut(indicators=[])):
        resp = client.get("/insights/summary")
    data = resp.json()
    assert "indicators" in data
    assert isinstance(data["indicators"], list)


def test_summary_indicator_shape(client):
    with patch(f"{SVC}.get_summary", return_value=SummaryOut(indicators=[_indicator()])):
        resp = client.get("/insights/summary")
    item = resp.json()["indicators"][0]
    for field in ("series_id", "series_name", "source", "latest_date", "latest_value"):
        assert field in item, f"Missing field: {field}"


def test_summary_values_correct(client):
    ind = _indicator(latest_date=date(2024, 6, 1), latest_value=3.5)
    with patch(f"{SVC}.get_summary", return_value=SummaryOut(indicators=[ind])):
        resp = client.get("/insights/summary")
    item = resp.json()["indicators"][0]
    assert item["latest_date"] == "2024-06-01"
    assert float(item["latest_value"]) == 3.5


# ---------------------------------------------------------------------------
# GET /insights/detection-quality
# ---------------------------------------------------------------------------

DQ_SVC = "app.services.insights"


@pytest.fixture(autouse=True)
def _clear_dq_cache():
    """Clear the JSON read cache around every detection-quality test
    so a patched loader is not shadowed by a prior call's cached
    value."""
    insights_svc._clear_detection_quality_cache()
    yield
    insights_svc._clear_detection_quality_cache()


SCORED = ["department_coverage", "department_reconciliation", "gross_margin_band"]
UNSCORED = [
    "revenue_band", "labor_pct_band", "avg_ticket_band",
    "transactions_band", "yoy_comp", "revenue_zscore_28d",
]


def _fake_raw(recall: float = 0.45, fpr: float = 0.05) -> dict:
    """A minimal valid detection_quality.json payload with overridable
    scored-rule recall and FPR so the verdict tests can hit both branches."""
    return {
        "global": {
            "injected_pairs": 100,
            "matched_pairs": int(round(recall * 100)),
            "recall": recall,
        },
        "by_anomaly_type": {
            "missing_department": {
                "injected": 10, "matched": 10, "recall": 1.0,
            },
        },
        "false_positive_rate": fpr,
        "false_positives": 5,
        "negative_universe": 100,
        "flag_rate": 0.1,
        "total_flags": 20,
        "total_metric_rows": 200,
        "scored_rules": {
            rule: {
                "target_anomaly_types": ["missing_department"],
                "target_store_days": 10,
                "flagged_store_days": 10,
                "true_positives": 10,
                "recall": 1.0,
                "false_positives": 0,
                "other_injected_store_days": 0,
            }
            for rule in SCORED
        },
        "unscored_rules": {
            rule: {
                "flagged_store_days": 2,
                "on_clean_store_days": 1,
                "on_injected_store_days": 1,
            }
            for rule in UNSCORED
        },
        "unlabelled_outlier_store_days": 3,
        "scope": {
            "matching": "store_day",
            "injected_anomaly_types": ["missing_department"],
            "scored_rule_ids": SCORED,
            "unscored_rule_ids": UNSCORED,
            "global_and_false_positive_rate_cover": "scored_rules",
        },
    }


def _fixture_raw() -> dict:
    return json.loads(
        Path(settings.resolved_detection_quality_path).read_text(encoding="utf-8")
    )


def test_detection_quality_endpoint_returns_200(client):
    """Structural: the endpoint is mounted, the bundled fixture loads,
    and a 200 comes back. Catches wiring errors without asserting
    specific values."""
    resp = client.get("/insights/detection-quality")
    assert resp.status_code == 200


def test_detection_quality_has_per_anomaly_type_block(client):
    """Structural: by_anomaly_type is non-empty and shaped as the
    portal expects (dict keyed by type name with injected/matched/
    recall fields per entry)."""
    body = client.get("/insights/detection-quality").json()
    assert isinstance(body["by_anomaly_type"], dict)
    assert body["by_anomaly_type"], "expected at least one anomaly-type entry"
    sample = next(iter(body["by_anomaly_type"].values()))
    for field in ("injected", "matched", "recall"):
        assert field in sample


def test_detection_quality_returns_global_recall_from_fixture(client):
    """The endpoint's recall equals the raw
    value read independently from the bundled JSON. Catches silent
    transforms in the load/serve path."""
    fixture_path = Path(settings.resolved_detection_quality_path)
    raw = json.loads(fixture_path.read_text(encoding="utf-8"))

    body = client.get("/insights/detection-quality").json()

    assert body["global"]["recall"] == raw["global"]["recall"]
    assert body["false_positive_rate"] == raw["false_positive_rate"]
    assert body["global"]["injected_pairs"] == raw["global"]["injected_pairs"]
    assert body["global"]["matched_pairs"] == raw["global"]["matched_pairs"]


def test_detection_quality_passes_contract_when_metrics_above_thresholds(client):
    """recall=0.45 and fpr=0.05 meet the thresholds (recall >= 0.35,
    fpr <= 0.10): passes is True and there are no reasons."""
    with patch(
        f"{DQ_SVC}._load_detection_quality_cached",
        return_value=_fake_raw(recall=0.45, fpr=0.05),
    ):
        body = client.get("/insights/detection-quality").json()
    assert body["contract"]["passes"] is True
    assert body["contract"]["reasons"] == []
    assert body["contract"]["global_recall_threshold"] == 0.35
    assert body["contract"]["fpr_threshold"] == 0.10


def test_detection_quality_fails_contract_when_recall_below_threshold(client):
    """recall=0.30 produces the recall reason and only that reason. The
    portal renders these strings verbatim."""
    with patch(
        f"{DQ_SVC}._load_detection_quality_cached",
        return_value=_fake_raw(recall=0.30, fpr=0.05),
    ):
        body = client.get("/insights/detection-quality").json()
    assert body["contract"]["passes"] is False
    assert len(body["contract"]["reasons"]) == 1
    assert "recall" in body["contract"]["reasons"][0].lower()


def test_detection_quality_fails_contract_when_fpr_above_threshold(client):
    """Recall passes and FPR fails: the FPR reason is reported."""
    with patch(
        f"{DQ_SVC}._load_detection_quality_cached",
        return_value=_fake_raw(recall=0.48, fpr=0.19),
    ):
        body = client.get("/insights/detection-quality").json()
    assert body["contract"]["passes"] is False
    assert any("false_positive_rate" in r for r in body["contract"]["reasons"])


def test_detection_quality_cache_avoids_repeated_disk_reads(client):
    """Structural: a second hit reuses the cached JSON. Asserted by
    counting Path.read_text calls on the resolved fixture - cache hit
    means the second request reads nothing from disk."""
    fixture_path = Path(settings.resolved_detection_quality_path)
    fixture_text = fixture_path.read_text(encoding="utf-8")

    call_count = {"n": 0}
    original_read_text = Path.read_text

    def counting_read_text(self, *args, **kwargs):
        if Path(self).resolve() == fixture_path.resolve():
            call_count["n"] += 1
            return fixture_text
        return original_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", counting_read_text):
        client.get("/insights/detection-quality")
        client.get("/insights/detection-quality")
        client.get("/insights/detection-quality")
    assert call_count["n"] == 1, (
        f"expected the cached loader to read the fixture once, "
        f"got {call_count['n']} reads"
    )


def test_detection_quality_rewrite_in_place_is_served(client, tmp_path, monkeypatch):
    """A new detection_quality.json written at the same live path is
    served on the next request."""
    insights_svc._clear_detection_quality_cache()
    fixture = json.loads(
        Path(settings.resolved_detection_quality_path).read_text(encoding="utf-8")
    )
    live = tmp_path / "detection_quality.json"
    live.write_text(json.dumps({**fixture, "total_flags": 1}), encoding="utf-8")
    monkeypatch.setattr(settings, "DETECTION_QUALITY_PATH", str(live))

    assert client.get("/insights/detection-quality").json()["total_flags"] == 1

    live.write_text(json.dumps({**fixture, "total_flags": 22}), encoding="utf-8")
    assert client.get("/insights/detection-quality").json()["total_flags"] == 22
    insights_svc._clear_detection_quality_cache()


# --- scored versus unscored rules ------------------------------------------

def test_detection_quality_serves_scored_and_unscored_rule_blocks(client):
    """The new report keys are served as the ETL wrote them."""
    raw = _fixture_raw()
    body = client.get("/insights/detection-quality").json()
    assert body["scored_rules"] == raw["scored_rules"]
    assert body["unscored_rules"] == raw["unscored_rules"]
    assert body["unlabelled_outlier_store_days"] == raw["unlabelled_outlier_store_days"]
    assert body["scope"] == raw["scope"]


def test_detection_quality_scored_rules_are_the_department_rules(client):
    body = client.get("/insights/detection-quality").json()
    assert sorted(body["scored_rules"]) == SCORED
    assert sorted(body["unscored_rules"]) == sorted(UNSCORED)
    assert body["scope"]["global_and_false_positive_rate_cover"] == "scored_rules"


def test_detection_quality_fixture_values(client):
    """Values read off the bundled report (the knot-shore chain): 824 of
    828 injected store-days found by the scored rules, no false
    positives, 1,289 flags in total."""
    body = client.get("/insights/detection-quality").json()
    assert body["global"]["injected_pairs"] == 828
    assert body["global"]["matched_pairs"] == 824
    assert body["false_positives"] == 0
    assert body["total_flags"] == 1289
    assert body["scored_rules"]["gross_margin_band"]["true_positives"] == 163
    assert body["unlabelled_outlier_store_days"] == 141
    assert body["scope"]["thresholds_derived_from_this_data"] is True
    assert "not an estimate of accuracy on real data" in body["scope"]["limits"]


def test_verdict_states_it_covers_only_the_scored_rules(client):
    """The pass/fail verdict is a regression floor for the scored
    department rules, not overall detection accuracy, and the payload
    says so."""
    contract = client.get("/insights/detection-quality").json()["contract"]
    assert contract["covers"] == "scored_rules"
    assert contract["rule_ids"] == SCORED
    assert "scored" in contract["description"]
    assert "not" in contract["description"]


def test_verdict_reasons_name_the_scored_rules(client):
    with patch(
        f"{DQ_SVC}._load_detection_quality_cached",
        return_value=_fake_raw(recall=0.30, fpr=0.19),
    ):
        reasons = client.get("/insights/detection-quality").json()["contract"]["reasons"]
    assert len(reasons) == 2
    assert all(r.startswith("scored rules:") for r in reasons)


def test_report_whose_rates_cover_other_rules_is_rejected(client):
    """The verdict wording assumes the global rates cover the scored rules.
    A report that says otherwise must not be served with that wording."""
    raw = _fake_raw()
    raw["scope"]["global_and_false_positive_rate_cover"] = "all_rules"
    with patch(f"{DQ_SVC}._load_detection_quality_cached", return_value=raw):
        with TestClient(app, raise_server_exceptions=False) as safe_client:
            resp = safe_client.get("/insights/detection-quality")
    assert resp.status_code == 500


def test_scope_keys_added_by_the_etl_are_served(client):
    """The ETL may add descriptive keys to scope (for example whether the
    thresholds were derived from this data); they pass through."""
    raw = _fake_raw()
    raw["scope"]["thresholds_derived_from_this_data"] = True
    raw["scope"]["limits"] = "Thresholds come from the same data they are scored on."
    with patch(f"{DQ_SVC}._load_detection_quality_cached", return_value=raw):
        scope = client.get("/insights/detection-quality").json()["scope"]
    assert scope["thresholds_derived_from_this_data"] is True
    assert scope["limits"] == "Thresholds come from the same data they are scored on."


def test_openapi_says_which_fields_cover_only_the_scored_rules(client):
    props = client.get("/openapi.json").json()["components"]["schemas"][
        "DetectionQualityOut"
    ]["properties"]
    for field in ("global", "false_positive_rate", "false_positives", "negative_universe"):
        assert "scored rules only" in props[field]["description"], field


# --- holdout evaluation and the scope fields that describe it ----------------

def _fake_holdout() -> dict:
    """A holdout block shaped like the ETL's, with values different from
    the top-level figures so a test can tell which block it is reading."""
    raw = _fake_raw()
    block = {key: raw[key] for key in (
        "global", "by_anomaly_type", "false_positive_rate", "false_positives",
        "negative_universe", "flag_rate", "total_flags", "total_metric_rows",
        "scored_rules", "unscored_rules", "unlabelled_outlier_store_days",
    )}
    block["seed"] = 43
    block["window"] = {"start": "2024-01-01", "end": "2025-12-31"}
    block["thresholds_refit"] = False
    block["global"] = {"injected_pairs": 50, "matched_pairs": 49, "recall": 0.98}
    return block


def test_bundled_report_serves_the_holdout_block(client):
    """Values read off the bundled report: the holdout seed is 43, the
    thresholds were not refit, and 818 of 820 injected store-days were found."""
    holdout = client.get("/insights/detection-quality").json()["holdout"]
    assert holdout["seed"] == 43
    assert holdout["window"] == {"start": "2024-01-01", "end": "2025-12-31"}
    assert holdout["thresholds_refit"] is False
    assert holdout["global"] == {
        "injected_pairs": 820, "matched_pairs": 818, "recall": pytest.approx(818 / 820),
    }
    assert holdout["false_positives"] == 0
    assert holdout["negative_universe"] == 15261
    assert holdout["total_flags"] == 1242
    assert holdout["unlabelled_outlier_store_days"] == 120
    assert sorted(holdout["scored_rules"]) == SCORED
    assert sorted(holdout["unscored_rules"]) == sorted(UNSCORED)
    assert holdout["by_anomaly_type"]["margin_outlier"]["injected"] == 161


def test_holdout_field_names_are_the_ones_the_etl_writes(client):
    body = client.get("/insights/detection-quality").json()
    assert sorted(body["holdout"]) == sorted([
        "seed", "window", "thresholds_refit", "global", "by_anomaly_type",
        "false_positive_rate", "false_positives", "negative_universe", "flag_rate",
        "total_flags", "total_metric_rows", "scored_rules", "unscored_rules",
        "unlabelled_outlier_store_days",
    ])


def test_scope_serves_the_window_and_the_training_seed(client):
    scope = client.get("/insights/detection-quality").json()["scope"]
    assert scope["window"] == {"start": "2024-01-01", "end": "2025-12-31"}
    assert scope["training_seed"] == 42


def test_top_level_figures_are_the_training_seed_and_not_the_holdout(client):
    body = client.get("/insights/detection-quality").json()
    assert body["global"]["injected_pairs"] == 828
    assert body["holdout"]["global"]["injected_pairs"] == 820


def test_limits_say_what_the_holdout_does_not_test(client):
    """The holdout must not read as proof of general accuracy: the ETL's
    limits text names what it leaves untested, and it is served whole."""
    limits = client.get("/insights/detection-quality").json()["scope"]["limits"]
    assert "does not test other anomaly types, rates or magnitude ranges" in limits
    assert "not an estimate of accuracy on real data" in limits


def test_report_without_a_holdout_is_still_served(client):
    raw = _fake_raw()
    with patch(f"{DQ_SVC}._load_detection_quality_cached", return_value=raw):
        resp = client.get("/insights/detection-quality")
    assert resp.status_code == 200
    body = resp.json()
    assert body["holdout"] is None
    assert body["scope"]["window"] is None
    assert body["scope"]["training_seed"] is None
    assert body["contract"]["passes"] is True


def test_report_with_a_holdout_is_served_and_the_verdict_ignores_it(client):
    """The verdict is computed from the top-level scored-rule figures only,
    so a holdout with poor recall does not change it."""
    raw = _fake_raw()
    raw["holdout"] = _fake_holdout()
    raw["holdout"]["global"] = {"injected_pairs": 100, "matched_pairs": 1, "recall": 0.01}
    raw["scope"]["window"] = {"start": "2024-01-01", "end": "2024-12-31"}
    raw["scope"]["training_seed"] = 7
    with patch(f"{DQ_SVC}._load_detection_quality_cached", return_value=raw):
        body = client.get("/insights/detection-quality").json()
    assert body["holdout"]["seed"] == 43
    assert body["holdout"]["global"]["recall"] == 0.01
    assert body["scope"]["training_seed"] == 7
    assert body["contract"]["passes"] is True


def test_holdout_that_does_not_fit_the_model_is_rejected(client):
    raw = _fake_raw()
    raw["holdout"] = _fake_holdout()
    del raw["holdout"]["scored_rules"]
    with patch(f"{DQ_SVC}._load_detection_quality_cached", return_value=raw):
        with TestClient(app, raise_server_exceptions=False) as safe_client:
            resp = safe_client.get("/insights/detection-quality")
    assert resp.status_code == 500


def test_openapi_says_the_holdout_is_not_a_general_accuracy_estimate(client):
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    description = schemas["DetectionQualityOut"]["properties"]["holdout"]["description"]
    assert "not an estimate of accuracy on real data" in description
    assert "holdout" in schemas["DetectionQualityOut"]["properties"]
    assert "window" in schemas["ScopeOut"]["properties"]
    assert "training_seed" in schemas["ScopeOut"]["properties"]
