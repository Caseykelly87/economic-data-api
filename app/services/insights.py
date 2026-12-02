"""Service layer for /insights/* endpoints that read JSON artifacts
rather than relational data.

The detection_quality.json artifact is produced upstream by the ETL's
evaluate_detection.py and copied byte-identical into app/fixtures/.
This module loads it, computes the pass/fail verdict for the scored
rules against the detection thresholds, and returns a
DetectionQualityOut. The contract thresholds live here
rather than in the JSON so the artifact stays a pure measurement;
the verdict is a derived view the API owns.
"""
import json
from functools import lru_cache
from pathlib import Path

import structlog

from app.core.config import settings
from app.core.metrics import grocery_data_source_total, service_call_total
from app.schemas.insights import (
    AnomalyTypeStatsOut,
    ContractOut,
    DetectionQualityOut,
    GlobalMetricsOut,
    HoldoutOut,
    ScopeOut,
    ScoredRuleOut,
    UnscoredRuleOut,
)
from app.services.grocery_files import require_file

# Detection pass thresholds, copied from CONTRACT_GLOBAL_RECALL and
# CONTRACT_FPR in the ETL's scripts/evaluate_detection.py. The copy is
# checked against tests/contracts/etl_contract.json.
CONTRACT_GLOBAL_RECALL = 0.35
CONTRACT_FPR = 0.10


logger = structlog.get_logger(__name__)


@lru_cache(maxsize=1)
def _load_detection_quality_cached(path: str, mtime_ns: int, size: int) -> dict:
    """Read and parse the JSON artifact. Keyed on path, mtime and size so
    a rewrite at the same path is picked up on the next request."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _clear_detection_quality_cache() -> None:
    """For tests that flip the resolved path and need a fresh read."""
    _load_detection_quality_cached.cache_clear()


CONTRACT_DESCRIPTION = (
    "Regression floor for the scored department rules only "
    "(rules with injected anomalies to score against). It is not a "
    "measure of overall detection accuracy; the other rules are "
    "reported under unscored_rules without recall or precision."
)


def _evaluate_contract(
    global_recall: float, fpr: float, scored_rule_ids: list[str]
) -> ContractOut:
    reasons: list[str] = []
    if global_recall < CONTRACT_GLOBAL_RECALL:
        reasons.append(
            f"scored rules: recall {global_recall:.3f} below threshold "
            f"{CONTRACT_GLOBAL_RECALL}"
        )
    if fpr > CONTRACT_FPR:
        reasons.append(
            f"scored rules: false_positive_rate {fpr:.3f} above threshold {CONTRACT_FPR}"
        )
    return ContractOut(
        covers="scored_rules",
        rule_ids=scored_rule_ids,
        description=CONTRACT_DESCRIPTION,
        global_recall_threshold=CONTRACT_GLOBAL_RECALL,
        fpr_threshold=CONTRACT_FPR,
        passes=not reasons,
        reasons=reasons,
    )


def build_detection_quality(raw: dict) -> DetectionQualityOut:
    """Validate a parsed detection_quality.json and add the verdict.
    Raises (KeyError, TypeError, pydantic.ValidationError) when the
    document does not fit the response model. Used by the endpoint and
    by the /health probe, so "readable" means "servable"."""
    # Validates that the global and false-positive figures cover the
    # scored rules, which the verdict wording depends on.
    scope = ScopeOut(**raw["scope"])
    global_block = GlobalMetricsOut(**raw["global"])
    contract = _evaluate_contract(
        global_recall=global_block.recall,
        fpr=raw["false_positive_rate"],
        scored_rule_ids=scope.scored_rule_ids,
    )
    return DetectionQualityOut(
        **{"global": global_block},
        by_anomaly_type={
            k: AnomalyTypeStatsOut(**v) for k, v in raw["by_anomaly_type"].items()
        },
        false_positive_rate=raw["false_positive_rate"],
        false_positives=raw["false_positives"],
        negative_universe=raw["negative_universe"],
        flag_rate=raw["flag_rate"],
        total_flags=raw["total_flags"],
        total_metric_rows=raw["total_metric_rows"],
        scored_rules={k: ScoredRuleOut(**v) for k, v in raw["scored_rules"].items()},
        unscored_rules={k: UnscoredRuleOut(**v) for k, v in raw["unscored_rules"].items()},
        unlabelled_outlier_store_days=raw["unlabelled_outlier_store_days"],
        scope=scope,
        holdout=HoldoutOut(**raw["holdout"]) if raw.get("holdout") is not None else None,
        contract=contract,
    )


def get_detection_quality() -> DetectionQualityOut:
    """Load detection_quality.json, compute the contract verdict, and
    return a DetectionQualityOut. Raises ServiceUnavailableError (HTTP
    503) when the file is missing."""
    path = require_file("detection_quality")
    logger.info("service_call_started", service="get_detection_quality")
    service_call_total.labels(service="get_detection_quality").inc()
    # The report is always a file, so its own source is the label.
    grocery_data_source_total.labels(source=settings.grocery_file("detection_quality")[1]).inc()

    stat = Path(path).stat()
    raw = _load_detection_quality_cached(path, stat.st_mtime_ns, stat.st_size)

    payload = build_detection_quality(raw)
    logger.info(
        "service_call_completed",
        service="get_detection_quality",
        contract_passes=payload.contract.passes,
    )
    return payload
