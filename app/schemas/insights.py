"""Response schemas for the /insights/* endpoints whose payload
shape is owned by the ETL artifact rather than a relational table.

The macro-economic /insights/summary endpoint reads its shape from
app.schemas.economic; the grocery-detection /insights/detection-quality
endpoint reads its shape from the ETL's detection_quality.json artifact,
which lives here so the detection-quality field names (some Python
keywords, some computed by the service) stay separate from the row
schemas in app.schemas.grocery.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GlobalMetricsOut(BaseModel):
    """The global block of detection_quality.json: injected store-days
    the scored rules were expected to find, and how many they found."""

    injected_pairs: int
    matched_pairs: int
    recall: float


class AnomalyTypeStatsOut(BaseModel):
    """Recall of the scored rules for one injected anomaly type."""

    injected: int
    matched: int
    recall: float


class ScoredRuleOut(BaseModel):
    """One rule that has injected anomalies to be scored against."""

    target_anomaly_types: list[str]
    target_store_days: int
    flagged_store_days: int
    true_positives: int
    recall: float
    false_positives: int
    other_injected_store_days: int


class UnscoredRuleOut(BaseModel):
    """One rule with no injected anomalies to score against. Its flags
    are unlabelled outliers, counted by the kind of store-day they hit."""

    flagged_store_days: int
    on_clean_store_days: int
    on_injected_store_days: int


class ScopeOut(BaseModel):
    """What the report's numbers cover. The global block, by_anomaly_type
    and the false-positive fields cover the scored rules only.

    Any further key the ETL adds to scope is passed through unchanged."""

    model_config = ConfigDict(extra="allow")

    matching: str
    injected_anomaly_types: list[str]
    scored_rule_ids: list[str]
    unscored_rule_ids: list[str]
    global_and_false_positive_rate_cover: Literal["scored_rules"]
    thresholds_derived_from_this_data: bool | None = Field(
        default=None,
        description="True when the band thresholds were derived from the same data the "
        "report scores. null when the report does not state it.",
    )
    limits: str | None = Field(
        default=None,
        description="What the figures can and cannot be used for, in the ETL's words. "
        "null when the report does not state it.",
    )


class ContractOut(BaseModel):
    """Pass/fail verdict the service computes from the scored rules'
    global recall and false-positive rate. It is a regression floor for
    those rules, not a measure of overall detection accuracy; ``covers``,
    ``rule_ids`` and ``description`` say so in the payload."""

    covers: Literal["scored_rules"]
    rule_ids: list[str]
    description: str
    global_recall_threshold: float
    fpr_threshold: float
    passes: bool
    reasons: list[str]


class DetectionQualityOut(BaseModel):
    """Detection-quality measurement payload.

    Mirrors the shape the ETL's evaluate_detection.py writes, plus the
    computed contract verdict. The ``global_`` alias is required because
    ``global`` is a Python keyword and cannot be a field name; the
    serialized JSON exposes it as ``global``.
    """

    model_config = ConfigDict(populate_by_name=True)

    global_: GlobalMetricsOut = Field(
        alias="global",
        description="Injected store-days and how many were found, for the scored rules only.",
    )
    by_anomaly_type: dict[str, AnomalyTypeStatsOut]
    false_positive_rate: float = Field(
        description="Share of clean store-days flagged, for the scored rules only."
    )
    false_positives: int = Field(
        description="Clean store-days flagged, for the scored rules only."
    )
    negative_universe: int = Field(
        description="Clean store-days the false-positive rate is taken over (scored rules only)."
    )
    flag_rate: float
    total_flags: int
    total_metric_rows: int
    scored_rules: dict[str, ScoredRuleOut]
    unscored_rules: dict[str, UnscoredRuleOut]
    unlabelled_outlier_store_days: int
    scope: ScopeOut
    contract: ContractOut
