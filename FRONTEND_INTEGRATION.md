# Frontend Integration Guide: Economic Data API

The contract between this API and any client. Field names, types and status codes here are what the code returns; the running service also publishes them at `/openapi.json`, `/docs` and `/redoc`.

Grocery examples below were produced against the bundled fixtures in `app/fixtures/`. Macro examples use the rows seeded in `tests/test_economic_service.py`, because there is no bundled macro data.

---

## 1. Connecting

- Base URL: `http://localhost:8000` in development; set by the deployment elsewhere. Keep it in configuration.
- Every endpoint is `GET`. There is no authentication.
- CORS: `CORS_ORIGINS` on the server lists allowed origins (`*` by default). A blocked origin is fixed on the server, not in the client.
- `X-Request-ID`: send a lowercase canonical UUID (for example from `crypto.randomUUID()`) and the API uses it for its log lines and echoes it back. Any other value is replaced with a new UUID. Every response carries the header, including 500s.

## 2. Data conventions

| Convention | Detail |
|---|---|
| Dates | `YYYY-MM-DD` strings. |
| Numbers | JSON numbers, never strings. |
| Nulls | `avg_basket_size`, `labor_cost_pct`, `average_labor_cost_pct`, `source`, `latest_date`, `latest_value` and observation `value` can be `null`. |
| Identifiers | `zip` and `county_fips` are 5-character zero-padded strings. `series_id` is an opaque string. |
| `source` (macro) | A label such as `FRED` or `BLS`. Treat it as open-ended. |
| Pagination | `limit` 1 to 200 (default 50), `offset` 0 to 100000 (default 0). Responses are `{total, limit, offset, items}`; `total` counts rows after filters. There are no next or previous links: `has_next = offset + limit < total`. Every paginated endpoint has a fixed sort order, so walking the pages returns each row once. |

## 3. Errors

| Code | Body | When |
|---|---|---|
| `400` | `{"detail": "start_date must be on or before end_date."}` | `start_date` after `end_date` on any endpoint that takes both |
| `404` | `{"detail": "Series 'XYZ' not found."}` | `/series/{series_id}` with an unknown id |
| `422` | `{"detail": [{"type", "loc", "msg", "input", "ctx"?}]}` | A parameter fails validation |
| `500` | `{"detail": "An internal server error occurred."}` | Unhandled error; no details are sent |
| `503` | `{"detail": "<reason>"}` | A dependency is missing; see below |

A `422` example, for `/store-metrics?store_id=9`:

```json
{
  "detail": [
    {
      "type": "less_than_equal",
      "loc": ["query", "store_id"],
      "msg": "Input should be less than or equal to 8",
      "input": "9",
      "ctx": {"le": 8}
    }
  ]
}
```

`503` reasons:

- Macro endpoints with no database configured: `"Macro database is not configured: set DB_HOST, DB_NAME, DB_USER."` (the list names only the missing variables).
- Grocery endpoints whose file does not exist: `"Grocery data file store_daily_metrics is not available."`
- `/health` when any grocery file cannot be read (see section 4.1).

A macro database that is configured but down makes the macro endpoints answer `500`.

---

## 4. Endpoints

### 4.1 `GET /health`

```json
{
  "status": "healthy",
  "version": "1.0.0",
  "grocery_pipeline": {
    "status": "healthy",
    "mode": "fixture",
    "files": {
      "store_daily_metrics": {"source": "fixture", "readable": true},
      "department_daily_metrics": {"source": "fixture", "readable": true},
      "anomaly_flags": {"source": "fixture", "readable": true},
      "dim_stores": {"source": "fixture", "readable": true},
      "detection_quality": {"source": "fixture", "readable": true}
    }
  },
  "macro_pipeline": {
    "status": "not_configured",
    "reason": "Macro database is not configured: set DB_HOST, DB_NAME, DB_USER."
  }
}
```

| Field | Values |
|---|---|
| `status` | `healthy`, `degraded` (macro `unavailable`, grocery fine) or `unhealthy` (grocery unavailable) |
| HTTP status | `200` for `healthy` and `degraded`, `503` for `unhealthy` |
| `grocery_pipeline.status` | `healthy` when all five files are readable, else `unavailable` |
| `grocery_pipeline.mode` | `live` (every file from its configured live path), `fixture` (every file from the bundled copies) or `mixed` |
| `grocery_pipeline.files.<name>.source` | `live` or `fixture`: where that file is actually read from |
| `grocery_pipeline.files.<name>.readable` | `true` if the file exists and parses |
| `macro_pipeline.status` | `healthy`, `unavailable` (with `reason: "database unreachable"`) or `not_configured` (with a `reason` naming the missing settings) |

The payload never contains filesystem paths. The data shapes of the other endpoints are the same in every mode, so a client has nothing to switch on; `mode` is there for operators checking a deployment.

### 4.2 `GET /store-metrics`

Store-day rows from `store_daily_metrics`, sorted by `date`, then `store_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int 1-8 | One store |
| `limit`, `offset` | int | Pagination |

`/store-metrics?store_id=1&start_date=2025-07-01&end_date=2025-07-31&limit=1`:

```json
{
  "total": 31,
  "limit": 1,
  "offset": 0,
  "items": [
    {
      "date": "2025-07-01",
      "store_id": 1,
      "total_sales": 92857.55,
      "transaction_count": 2423,
      "avg_basket_size": 38.32338010730499,
      "labor_cost_pct": 0.1107
    }
  ]
}
```

### 4.3 `GET /department-metrics`

Store-day-department rows from `department_daily_metrics`, sorted by `date`, `store_id`, `department_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int 1-8 | One store |
| `department_id` | int 1-10 | One department |
| `limit`, `offset` | int | Pagination |

`/department-metrics?store_id=3&start_date=2025-07-01&end_date=2025-07-31&limit=1`:

```json
{
  "total": 310,
  "limit": 1,
  "offset": 0,
  "items": [
    {
      "date": "2025-07-01",
      "store_id": 3,
      "department_id": 1,
      "net_sales": 11165.44,
      "transactions": 312,
      "units_sold": 960,
      "gross_margin_pct": 0.4796
    }
  ]
}
```

Rows are **not unique** on (`date`, `store_id`, `department_id`). The simulation injects missing departments and exact duplicate department rows on purpose, and the ETL keeps them so detection can flag them (`department_coverage`, `department_reconciliation`). The API serves the rows exactly as they are in the file: it does not drop, merge or count around duplicates, and `total` includes them. A client that sums `net_sales` over a store-day with a duplicate overstates it: store 7 on 2024-02-03 has eleven rows summing to 76,433.63, while the store-day `total_sales` is 69,673.76, which is what the sum gives after dropping exact duplicate rows. To total a store-day, use `/store-metrics` or drop exact duplicates first. Paging is still complete: walking all pages returns every row, duplicates included, once.

### 4.4 `GET /anomalies`

Detection flags from `anomaly_flags`, sorted by `date`, `store_id`, `rule_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int 1-8 | One store |
| `severity_level` | `info`, `warning`, `critical` | One severity |
| `rule_id` | `revenue_band`, `labor_pct_band`, `avg_ticket_band`, `transactions_band`, `yoy_comp`, `revenue_zscore_28d`, `department_coverage`, `gross_margin_band`, `department_reconciliation` | One rule; any other value is a 422 |
| `limit`, `offset` | int | Pagination |

`/anomalies?severity_level=critical&limit=1`:

```json
{
  "total": 69,
  "limit": 1,
  "offset": 0,
  "items": [
    {
      "date": "2024-01-03",
      "store_id": 7,
      "rule_id": "labor_pct_band",
      "actual_value": 0.1678,
      "expected_low": 0.1152,
      "expected_high": 0.1368,
      "distance_from_band": 0.031,
      "severity_score": 2.8703703703703702,
      "severity_level": "critical"
    }
  ]
}
```

Use `severity_level` for display buckets rather than thresholding `severity_score`; the ETL owns the bucket boundaries. The rule definitions and band thresholds live in the ETL (`src/detect_rules.py`, `config/detection_rules.yaml`). Not every accepted `rule_id` has to fire in a given dataset; filtering on one that does not returns `total: 0`.

### 4.5 `GET /dashboard-summary`

One request with the totals for a window. `start_date` and `end_date` are both required.

`/dashboard-summary?start_date=2025-07-01&end_date=2025-07-31` (trend cut to two days):

```json
{
  "start_date": "2025-07-01",
  "end_date": "2025-07-31",
  "total_sales": 19806324.21,
  "total_transactions": 578515,
  "average_labor_cost_pct": 0.119931,
  "top_stores_by_revenue": [
    {"store_id": 2, "total_sales": 3676463.0},
    {"store_id": 1, "total_sales": 3203311.76},
    {"store_id": 3, "total_sales": 2861502.98},
    {"store_id": 4, "total_sales": 2314011.62},
    {"store_id": 6, "total_sales": 2121993.73}
  ],
  "exception_count_by_severity": [
    {"severity_level": "info", "count": 1},
    {"severity_level": "warning", "count": 10},
    {"severity_level": "critical", "count": 3}
  ],
  "daily_sales_trend": [
    {"date": "2025-07-01", "total_sales": 591852.69, "transaction_count": 17465},
    {"date": "2025-07-02", "total_sales": 618648.66, "transaction_count": 18058}
  ]
}
```

- `top_stores_by_revenue` has at most five entries, highest first.
- `exception_count_by_severity` always lists all three levels, in the order `info`, `warning`, `critical`, including zero counts.
- Totals come from `/store-metrics` rows only, so department duplicates do not affect them. Severity counts count flag rows, one per rule per store-day.
- A window with no data returns zero totals, empty lists and `average_labor_cost_pct: null`.

### 4.6 `GET /dim-stores`

All stores as a flat array, sorted by `store_id`. No parameters, no pagination. First entry:

```json
{
  "store_id": 1,
  "store_name": "Knot Shore - Kirkwood",
  "address": "10250 Manchester Rd",
  "city": "Kirkwood",
  "zip": "63122",
  "county_fips": "29189",
  "trade_area_profile": "suburban-family",
  "sqft": 45000,
  "open_date": "2009-04-15",
  "base_daily_revenue": 95000.0
}
```

`trade_area_profile` is one of `suburban-family`, `urban-dense`, `value-market`. `base_daily_revenue` is a simulation parameter, not an observed value.

### 4.7 `GET /insights/detection-quality`

How well the ETL's detection rules found the anomalies the simulation injected. The numbers come from the ETL's `detection_quality.json`, served as written; the API adds `contract`.

Scope matters here. Only three rules have injected anomalies to be scored against: `department_coverage`, `department_reconciliation` and `gross_margin_band` (`scope.scored_rule_ids`). **`global`, `by_anomaly_type`, `false_positive_rate`, `false_positives` and `negative_universe` cover those three rules only** (`scope.global_and_false_positive_rate_cover` is `"scored_rules"`). The other six rules (`scope.unscored_rule_ids`) are value-band rules with nothing injected to compare against; `unscored_rules` counts their flags on clean and injected store-days, and `unlabelled_outlier_store_days` counts clean store-days flagged only by them. No recall or precision exists for those rules, and none is reported.

`contract` is a pass/fail **regression floor for the scored rules**: their recall must be at least `global_recall_threshold` (0.35) and their false-positive rate at most `fpr_threshold` (0.10). It is not a measure of overall detection accuracy. `covers` is always `"scored_rules"`, `rule_ids` lists the rules it covers, and `description` states the scope in a sentence the client can show next to the verdict. `reasons` lists each failed condition, each starting with `scored rules:`. The API refuses to serve a report whose `scope` says the global rates cover anything other than the scored rules.

```json
{
  "global": {"injected_pairs": 297, "matched_pairs": 295, "recall": 0.9932659932659933},
  "by_anomaly_type": {
    "duplicate_row": {"injected": 29, "matched": 29, "recall": 1.0},
    "integrity_breach": {"injected": 111, "matched": 111, "recall": 1.0},
    "margin_outlier": {"injected": 69, "matched": 67, "recall": 0.9710144927536232},
    "missing_department": {"injected": 88, "matched": 88, "recall": 1.0}
  },
  "false_positive_rate": 0.0,
  "false_positives": 0,
  "negative_universe": 5551,
  "flag_rate": 0.08139534883720931,
  "total_flags": 476,
  "total_metric_rows": 5848,
  "scored_rules": {
    "department_coverage": {"target_anomaly_types": ["missing_department", "duplicate_row"], "target_store_days": 117, "flagged_store_days": 117, "true_positives": 117, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 0},
    "department_reconciliation": {"target_anomaly_types": ["integrity_breach"], "target_store_days": 111, "flagged_store_days": 140, "true_positives": 111, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 29},
    "gross_margin_band": {"target_anomaly_types": ["margin_outlier"], "target_store_days": 69, "flagged_store_days": 67, "true_positives": 67, "recall": 0.9710144927536232, "false_positives": 0, "other_injected_store_days": 0}
  },
  "unscored_rules": {
    "revenue_band": {"flagged_store_days": 19, "on_clean_store_days": 12, "on_injected_store_days": 7},
    "labor_pct_band": {"flagged_store_days": 64, "on_clean_store_days": 11, "on_injected_store_days": 53},
    "avg_ticket_band": {"flagged_store_days": 10, "on_clean_store_days": 10, "on_injected_store_days": 0},
    "transactions_band": {"flagged_store_days": 22, "on_clean_store_days": 12, "on_injected_store_days": 10},
    "yoy_comp": {"flagged_store_days": 18, "on_clean_store_days": 12, "on_injected_store_days": 6},
    "revenue_zscore_28d": {"flagged_store_days": 19, "on_clean_store_days": 11, "on_injected_store_days": 8}
  },
  "unlabelled_outlier_store_days": 61,
  "scope": {
    "matching": "store_day",
    "injected_anomaly_types": ["duplicate_row", "integrity_breach", "margin_outlier", "missing_department"],
    "scored_rule_ids": ["department_coverage", "department_reconciliation", "gross_margin_band"],
    "unscored_rule_ids": ["revenue_band", "labor_pct_band", "avg_ticket_band", "transactions_band", "yoy_comp", "revenue_zscore_28d"],
    "global_and_false_positive_rate_cover": "scored_rules",
    "window": {"start": "2024-01-01", "end": "2025-12-31"},
    "training_seed": 42,
    "thresholds_derived_from_this_data": true,
    "limits": "The thresholds were fitted on the training seed's labelled sim data, with the injected store-days excluded, and are reported on that data and on a holdout seed they were not fitted on. The holdout has different anomaly counts, dates, stores and departments and its own clean-day distribution, so it tests against fitting to specific injected instances. It does not test other anomaly types, rates or magnitude ranges: the sim uses the same 5% rate, type weights and size ranges for every seed. Both sets of figures are a regression check on this sim, not an estimate of accuracy on real data."
  },
  "holdout": {
    "seed": 43,
    "window": {"start": "2024-01-01", "end": "2025-12-31"},
    "thresholds_refit": false,
    "global": {"injected_pairs": 313, "matched_pairs": 313, "recall": 1.0},
    "by_anomaly_type": {
      "duplicate_row": {"injected": 27, "matched": 27, "recall": 1.0},
      "integrity_breach": {"injected": 133, "matched": 133, "recall": 1.0},
      "margin_outlier": {"injected": 60, "matched": 60, "recall": 1.0},
      "missing_department": {"injected": 93, "matched": 93, "recall": 1.0}
    },
    "false_positive_rate": 0.0,
    "false_positives": 0,
    "negative_universe": 5535,
    "flag_rate": 0.08378932968536251,
    "total_flags": 490,
    "total_metric_rows": 5848,
    "scored_rules": {
      "department_coverage": {"target_anomaly_types": ["missing_department", "duplicate_row"], "target_store_days": 120, "flagged_store_days": 120, "true_positives": 120, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 0},
      "department_reconciliation": {"target_anomaly_types": ["integrity_breach"], "target_store_days": 133, "flagged_store_days": 160, "true_positives": 133, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 27},
      "gross_margin_band": {"target_anomaly_types": ["margin_outlier"], "target_store_days": 60, "flagged_store_days": 60, "true_positives": 60, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 0}
    },
    "unscored_rules": {
      "revenue_band": {"flagged_store_days": 10, "on_clean_store_days": 5, "on_injected_store_days": 5},
      "labor_pct_band": {"flagged_store_days": 77, "on_clean_store_days": 16, "on_injected_store_days": 61},
      "avg_ticket_band": {"flagged_store_days": 15, "on_clean_store_days": 15, "on_injected_store_days": 0},
      "transactions_band": {"flagged_store_days": 8, "on_clean_store_days": 3, "on_injected_store_days": 5},
      "yoy_comp": {"flagged_store_days": 20, "on_clean_store_days": 9, "on_injected_store_days": 11},
      "revenue_zscore_28d": {"flagged_store_days": 20, "on_clean_store_days": 17, "on_injected_store_days": 3}
    },
    "unlabelled_outlier_store_days": 61
  },
  "contract": {"covers": "scored_rules", "rule_ids": ["department_coverage", "department_reconciliation", "gross_margin_band"], "description": "Regression floor for the scored department rules only (rules with injected anomalies to score against). It is not a measure of overall detection accuracy; the other rules are reported under unscored_rules without recall or precision.", "global_recall_threshold": 0.35, "fpr_threshold": 0.1, "passes": true, "reasons": []}
}
```

`scope.thresholds_derived_from_this_data` is `true` when the band thresholds were set from the same simulated data the report scores, and `scope.limits` is the ETL's own text on what the figures can be used for; show it whole, next to the numbers, and do not paraphrase it. `scope.window` is the date range of the simulated data (`start`, `end`) and `scope.training_seed` is the simulation seed the thresholds were fitted on and the top-level figures are scored on. All four are `null` in a report that does not state them, and any further key the ETL adds to `scope` is passed through.

**`holdout`** repeats the scoring on a second simulation seed whose data the thresholds were not fitted on. It is `null` when the report has no holdout, so check for it before rendering. Fields: `seed`, `window` (`start`, `end`), `thresholds_refit` (false), `global`, `by_anomaly_type`, `false_positive_rate`, `false_positives`, `negative_universe`, `flag_rate`, `total_flags`, `total_metric_rows`, `scored_rules`, `unscored_rules` and `unlabelled_outlier_store_days`, each with the same shape and meaning as the top-level field of the same name, and `global`, `by_anomaly_type` and the false-positive fields again covering the scored rules only. The top-level fields stay the training seed's figures; `contract` is computed from them and ignores the holdout.

What the holdout shows and what it does not: it tests against fitting to the specific injected instances of the training seed, because the second seed has different anomaly counts, dates, stores and departments. It does not test other anomaly types, rates or magnitude ranges, since the simulation uses the same 5% rate, type weights and size ranges for every seed. A high holdout recall is a regression check on this simulation. Do not present it as proof of general accuracy or as an estimate of accuracy on real data.

`flag_rate` and `total_flags` count flags from all nine rules. The keys of `by_anomaly_type`, `scored_rules` and `unscored_rules` come from the data; do not hard-code them.

### 4.8 `GET /insights/summary` (macro)

Latest value of every series in `public_analytics.mart_economic_summary`, sorted by `series_id`.

```json
{
  "indicators": [
    {"series_id": "CPIAUCSL", "series_name": "CPI", "source": "BLS", "latest_date": "2024-03-01", "latest_value": 312.2},
    {"series_id": "UNRATE", "series_name": "Unemployment", "source": "BLS", "latest_date": "2024-03-01", "latest_value": 3.9}
  ]
}
```

### 4.9 `GET /series` (macro)

Paginated catalogue from `raw.dim_series`, sorted by `series_id`. Takes `limit` and `offset` only.

```json
{
  "total": 5,
  "limit": 2,
  "offset": 0,
  "items": [
    {"series_id": "AHETPI", "series_name": "Average Hourly Earnings", "source": null},
    {"series_id": "CPIAUCSL", "series_name": "Consumer Price Index", "source": "BLS"}
  ]
}
```

### 4.10 `GET /series/{series_id}` (macro)

One series with every observation, oldest first. `start_date` and `end_date` narrow the observations (inclusive). Observations whose stored date is not `YYYY-MM-DD` are skipped. Unknown ids return `404`.

```json
{
  "series_id": "CPIAUCSL",
  "series_name": "Consumer Price Index",
  "source": "BLS",
  "observations": [
    {"observation_date": "2024-01-01", "value": 310.3},
    {"observation_date": "2024-02-01", "value": 311.1},
    {"observation_date": "2024-03-01", "value": 312.2}
  ]
}
```

### 4.11 `GET /metrics/inflation`, `/metrics/unemployment`, `/metrics/gdp` (macro)

One array entry per series in `public_analytics.mart_inflation`, `mart_labor_market` and `mart_gdp` respectively, sorted by `series_id`, each with its observations (oldest first) and the latest one within the filters. Not paginated.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds on `observation_date` |
| `series_id` | string | One series |

`/metrics/inflation?series_id=CPIAUCSL`:

```json
[
  {
    "series_id": "CPIAUCSL",
    "series_name": "CPI",
    "source": "BLS",
    "latest_date": "2024-03-01",
    "latest_value": 312.2,
    "observations": [
      {"observation_date": "2024-01-01", "value": 310.3},
      {"observation_date": "2024-02-01", "value": 311.1},
      {"observation_date": "2024-03-01", "value": 312.2}
    ]
  }
]
```

### 4.12 `GET /metrics`

Prometheus metrics in text format, for scrapers rather than UI clients. It shares the `/metrics` prefix with the macro routes above but is a separate endpoint.

---

## 5. Request patterns

- Check `/health` first. `unhealthy` means grocery data cannot be served; `macro_pipeline.status` other than `healthy` means the macro endpoints will fail.
- Loading a whole grocery dataset means paging with `limit=200` until `offset + limit >= total`. Filter by `store_id` and dates where the view allows it, and prefer `/dashboard-summary` for totals.
- Ignore unknown fields in responses, so an added optional field does not break the client.

## 6. Data modes

The grocery endpoints read each file from its configured live path, or from the copy bundled with the API when no live path is set. The bundled copies are the ETL's canonical output for a two-year run of the simulation engine: synthetic data for eight stores and ten departments. Response shapes are identical in both cases; switching to live data is a server setting and needs no client change.
