# Frontend Integration Guide: Economic Data API

The contract between this API and any client. Field names, types and status codes here are what the code returns; the running service also publishes them at `/openapi.json`, `/docs` and `/redoc`.

Grocery examples below were produced against the bundled fixtures in `app/fixtures/`; in database mode the same requests return the same payloads for the same dates, and the data extends past 2025. Macro examples use the rows seeded in `tests/test_economic_service.py`, because there is no bundled macro data.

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
| `404` | `{"detail": "Series 'XYZ' not found."}` | `/series/{series_id}` with an unknown id; `/summary/stores/{id}` and `/summary/departments/{id}` with an unknown store or department |
| `422` | `{"detail": [{"type", "loc", "msg", "input", "ctx"?}]}` | A parameter fails validation |
| `500` | `{"detail": "An internal server error occurred."}` | Unhandled error; no details are sent |
| `503` | `{"detail": "<reason>"}`; grocery endpoints add `reason` and `data_through` | A dependency is missing or the grocery database is not serving; see below |

A `422` example, for `/store-metrics?store_id=0` (ids start at 1; an id above the highest one in the data is not an error and returns an empty page):

```json
{
  "detail": [
    {
      "type": "greater_than_equal",
      "loc": [
        "query",
        "store_id"
      ],
      "msg": "Input should be greater than or equal to 1",
      "input": "0",
      "ctx": {
        "ge": 1
      }
    }
  ]
}
```

`503` reasons:

- Macro endpoints with no database configured: `"Macro database is not configured: set DATABASE_URL, or DB_HOST, DB_NAME, DB_USER."` (the list names only the missing variables).
- Macro endpoints when the database does not answer: `"The database is not available."`
- Any grocery endpoint while the database is busy (no free connection in time, a statement cancelled by the server's timeout, or a server that refuses the connection because it is starting up or has no slot free): `{"detail": "The database is busy. Retry shortly.", "reason": "busy", "data_through": "2025-12-31"}` with a `Retry-After: 5` header. Retry after that many seconds; the next request reads the database again.
- A grocery request while a configured database is not serving (`reason`: `unreachable`, `error` when it answered with an error such as a missing grant, or `empty` when it has no grocery rows yet), when the request reaches past the last date of the bundled files: `{"detail": "...", "reason": "unreachable", "data_through": "2025-12-31"}` with `Retry-After` (seconds until the API tries the database again, at most 30). `data_through` is the files' last date. "Reaches past" means an `end_date` after that date, no `end_date`, or an endpoint without a date range (`/dim-stores` and every `/summary/*` page except a dated `/summary/exceptions`).
- Grocery endpoints whose file does not exist: `"Grocery data file store_daily_metrics is not available."`
- `/health` when a grocery data set cannot be read (see section 4.1).

While a configured database is not serving, a request that ends on or before the files' last date is answered from the bundled files with `served_from: "fixture"`, and `freshness.stale` is `true`. Show a range the API answered with 503 as unavailable, never as zero.

Every grocery data response says what answered it. The row endpoints (`/store-metrics`, `/department-metrics`, `/anomalies`) and `/dashboard-summary` carry `served_from` (`landing` for the database, `fixture` for the files) and `data_through` (the latest date of the store data in that source) at the top level; the `/summary/*` pages carry `served_from` (`mart`, `landing` or `fixture`) and `data_through`. `/dim-stores` answers a list, so it sends the two values as the headers `X-Served-From` and `X-Data-Through`. Rows after `data_through` do not exist in that source: an empty page for a later range means "not in this source", not "zero". With no database configured (the bundled files are the data) nothing is refused.

---

## 4. Endpoints

### 4.1 `GET /health`

Fixture mode, no database configured:

```json
{
  "status": "healthy",
  "version": "1.0.0",
  "grocery_pipeline": {
    "status": "healthy",
    "mode": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "datasets": {
      "store_daily_metrics": {
        "source": "fixture",
        "readable": true,
        "data_through": "2025-12-31"
      },
      "department_daily_metrics": {
        "source": "fixture",
        "readable": true,
        "data_through": "2025-12-31"
      },
      "anomaly_flags": {
        "source": "fixture",
        "readable": true,
        "data_through": "2025-12-31"
      },
      "dim_stores": {
        "source": "fixture",
        "readable": true,
        "data_through": null
      },
      "detection_quality": {
        "source": "fixture",
        "readable": true,
        "data_through": null
      }
    },
    "chain_id": null,
    "served_from": "fixture",
    "marts": null,
    "recent_runs": [],
    "on_target": null,
    "target_data_through": "2026-12-01"
  },
  "macro_pipeline": {
    "status": "not_configured",
    "reason": "Macro database is not configured: set DATABASE_URL, or DB_HOST, DB_NAME, DB_USER.",
    "last_refresh": null
  }
}
```

| Field | Values |
|---|---|
| `status` | `healthy`, `degraded` (macro `unavailable`, grocery fine) or `unhealthy` (grocery unavailable) |
| HTTP status | `200` for `healthy` and `degraded`, `503` for `unhealthy` |
| `grocery_pipeline.status` | `healthy` when every data set is readable, else `unavailable` |
| `grocery_pipeline.mode` | `database`; or for the files `live` (every file from its configured live path), `fixture` (every file from the bundled copies) or `mixed` |
| `grocery_pipeline.reason` | why the files are served: `not_configured`, `unreachable`, `error` or `empty`; `null` in database mode |
| `grocery_pipeline.data_through` | latest date in the store daily metrics |
| `grocery_pipeline.last_run` | `{run_id, status, started_at, finished_at}` of the latest pipeline run, or `null` |
| `grocery_pipeline.stale` | database mode: `data_through` is more than 2 days before today's date in America/Chicago. Always `true` while a configured database is not serving (`reason` set); `false` for files with no database configured |
| `grocery_pipeline.datasets.<name>.source` | `database`, `live` or `fixture` |
| `grocery_pipeline.datasets.<name>.readable` | `true` if the data set can be read |
| `grocery_pipeline.datasets.<name>.data_through` | latest date for the three daily data sets, `null` for the others |
| `grocery_pipeline.served_from` | what the `/summary/*` endpoints answer from: `mart` (every mart current), `landing` (at least one summary falls back to the landing tables) or `fixture` (file mode) |
| `grocery_pipeline.chain_id` | the chain the database holds (`reference-8`, `knot-shore`, ...): the chain of its latest successful run that names one. `null` in file mode and before any run names a chain |
| `grocery_pipeline.marts` | database mode: each dbt mart the summaries read, `{readable, current, data_through}` (`current`: it covers the latest load; `data_through` is `null` for `dim_store`); `null` in file mode. A mart that cannot be read changes no status |
| `grocery_pipeline.recent_runs` | the last 7 rows of `ops.pipeline_runs`, newest first: `{run_id, status, macro_status, trigger, chain_id, started_at, finished_at, duration_seconds, rows_store, rows_department, rows_flags}` (times in UTC; `duration_seconds` and `finished_at` are `null` while the run is unfinished; `trigger` is what started the run, as the platform records it: `cloud-scheduler`, `github-schedule`, `manual` or `compose-rehearsal`; `null` for a run started without one and until the ETL's `trigger` column exists). `[]` in file mode or when the run log cannot be read. Changes no status |
| `grocery_pipeline.target_data_through` | the date the data should reach now: yesterday in America/Chicago once 09:00 there has passed, the day before yesterday until then. Always present |
| `grocery_pipeline.on_target` | database mode: `data_through` has reached `target_data_through`. `null` in file mode. Changes no status |
| `macro_pipeline.status` | `healthy`, `unavailable` (with `reason: "database unreachable"`) or `not_configured` (with a `reason` naming the missing settings) |
| `macro_pipeline.last_refresh` | `{status, run_id, finished_at}` of the latest pipeline run whose `macro_status` is set and not `skipped` (`status` is that `macro_status`: `succeeded` or `failed`; `finished_at` in UTC, `null` while the run is unfinished), or `null` when there is no such run, no database answers or the run log cannot be read. Information only: it changes no status |

The payload never contains filesystem paths, hosts or credentials. The data shapes of the other endpoints are the same in every mode, so a client has nothing to switch on.

### 4.2 `GET /store-metrics`

Store-day rows from `store_daily_metrics`, sorted by `date`, then `store_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int, 1 or more | One store; an unknown id returns an empty page |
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
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31"
}
```

### 4.3 `GET /department-metrics`

Store-day-department rows from `department_daily_metrics`, sorted by `date`, `store_id`, `department_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int, 1 or more | One store; an unknown id returns an empty page |
| `department_id` | int, 1 or more | One department; an unknown id returns an empty page |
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
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31"
}
```

Rows are **not unique** on (`date`, `store_id`, `department_id`). The simulation injects missing departments and exact duplicate department rows on purpose, and the ETL keeps them so detection can flag them (`department_coverage`, `department_reconciliation`). The API serves the rows exactly as they are in the file: it does not drop, merge or count around duplicates, and `total` includes them. A client that sums `net_sales` over a store-day with a duplicate overstates it: store 7 on 2024-02-03 has eleven rows summing to 76,433.63, while the store-day `total_sales` is 69,673.76, which is what the sum gives after dropping exact duplicate rows. To total a store-day, use `/store-metrics` or drop exact duplicates first. Paging is still complete: walking all pages returns every row, duplicates included, once.

### 4.4 `GET /anomalies`

Detection flags from `anomaly_flags`, sorted by `date`, `store_id`, `rule_id`.

| Param | Type | Description |
|---|---|---|
| `start_date`, `end_date` | date | Inclusive bounds |
| `store_id` | int, 1 or more | One store; an unknown id returns an empty page |
| `severity_level` | `info`, `warning`, `critical` | One severity |
| `rule_id` | `revenue_band`, `labor_pct_band`, `avg_ticket_band`, `transactions_band`, `yoy_comp`, `revenue_zscore_28d`, `department_coverage`, `gross_margin_band`, `department_reconciliation` | One rule; any other value is a 422 |
| `limit`, `offset` | int | Pagination |

`/anomalies?severity_level=critical&limit=1`:

```json
{
  "total": 158,
  "limit": 1,
  "offset": 0,
  "items": [
    {
      "date": "2024-01-03",
      "store_id": 7,
      "rule_id": "labor_pct_band",
      "actual_value": 0.1678,
      "expected_low": 0.11670000000000001,
      "expected_high": 0.13670000000000002,
      "distance_from_band": 0.03109999999999999,
      "severity_score": 3.109999999999999,
      "severity_level": "critical"
    }
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31"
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
  "total_sales": 59978319.93,
  "total_transactions": 1705431,
  "average_labor_cost_pct": 0.118631,
  "top_stores_by_revenue": [
    {"store_id": 2, "total_sales": 3676463.0},
    {"store_id": 13, "total_sales": 3584130.39},
    {"store_id": 18, "total_sales": 3509033.56},
    {"store_id": 10, "total_sales": 3421126.88},
    {"store_id": 21, "total_sales": 3310519.19}
  ],
  "exception_count_by_severity": [
    {"severity_level": "info", "count": 2},
    {"severity_level": "warning", "count": 25},
    {"severity_level": "critical", "count": 6}
  ],
  "daily_sales_trend": [
    {"date": "2025-07-01", "total_sales": 1785487.77, "transaction_count": 50814},
    {"date": "2025-07-02", "total_sales": 1872288.11, "transaction_count": 53140}
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31"
}
```

- `top_stores_by_revenue` has at most five entries, highest first.
- `exception_count_by_severity` always lists all three levels, in the order `info`, `warning`, `critical`, including zero counts.
- Totals come from `/store-metrics` rows only, so department duplicates do not affect them. Severity counts count flag rows, one per rule per store-day.
- A window with no data in the source returns zero totals, empty lists and `average_labor_cost_pct: null`; compare `end_date` with `data_through` before showing those zeros. With a configured database that is not serving, a window past the files is a 503 instead.

### 4.6 `GET /dim-stores`

The stores open by the last date of the store data, as a flat array sorted by `store_id`. No parameters, no pagination. The headers `X-Served-From` and `X-Data-Through` say what answered and its last date. A store of the chain that opens later is not listed until the data reaches its opening day. First entry:

```json
{
  "store_id": 1,
  "store_name": "Knot Shore - Kirkwood",
  "street": "Manchester Rd",
  "subdivision": "Kirkwood",
  "city": "Kirkwood",
  "zip": "63122",
  "county_fips": "29189",
  "trade_area_profile": "suburban-family",
  "sqft": 45000,
  "open_date": "2009-04-15",
  "base_daily_revenue": 95000.0,
  "close_date": null,
  "region": "St. Louis County West",
  "address": "Manchester Rd",
  "is_open": true
}
```

`street` is a street name without a house number and `subdivision` the neighbourhood or subdivision; `city`, `zip`, `county_fips`, `street`, `subdivision` and `region` are `null` for a chain without places (the shipped chains have them). `close_date` is the first day the store no longer trades (`null` while it trades) and `is_open` says whether it trades on the last date of the data. `address` holds the same value as `street`, for clients written before `street` existed; on a database the ETL has not yet migrated it holds the earlier street line and `street` is `null`. `trade_area_profile` is the store's profile (`suburban-family`, `urban-dense` or `value-market` in the shipped chains; read the values from the data). `base_daily_revenue` is a simulation parameter, not an observed value.

### 4.7 `GET /insights/detection-quality`

How well the ETL's detection rules found the anomalies the simulation injected. The numbers come from the ETL's `detection_quality.json`, served as written; the API adds `contract`.

Scope matters here. Only three rules have injected anomalies to be scored against: `department_coverage`, `department_reconciliation` and `gross_margin_band` (`scope.scored_rule_ids`). **`global`, `by_anomaly_type`, `false_positive_rate`, `false_positives` and `negative_universe` cover those three rules only** (`scope.global_and_false_positive_rate_cover` is `"scored_rules"`). The other six rules (`scope.unscored_rule_ids`) are value-band rules with nothing injected to compare against; `unscored_rules` counts their flags on clean and injected store-days, and `unlabelled_outlier_store_days` counts clean store-days flagged only by them. No recall or precision exists for those rules, and none is reported.

`contract` is a pass/fail **regression floor for the scored rules**: their recall must be at least `global_recall_threshold` (0.35) and their false-positive rate at most `fpr_threshold` (0.10). It is not a measure of overall detection accuracy. `covers` is always `"scored_rules"`, `rule_ids` lists the rules it covers, and `description` states the scope in a sentence the client can show next to the verdict. `reasons` lists each failed condition, each starting with `scored rules:`. The API refuses to serve a report whose `scope` says the global rates cover anything other than the scored rules.

```json
{
  "global": {"injected_pairs": 828, "matched_pairs": 824, "recall": 0.9951690821256038},
  "by_anomaly_type": {
    "duplicate_row": {"injected": 90, "matched": 90, "recall": 1.0},
    "integrity_breach": {"injected": 336, "matched": 336, "recall": 1.0},
    "margin_outlier": {"injected": 167, "matched": 163, "recall": 0.9760479041916168},
    "missing_department": {"injected": 235, "matched": 235, "recall": 1.0}
  },
  "false_positive_rate": 0.0,
  "false_positives": 0,
  "negative_universe": 15253,
  "flag_rate": 0.08015670667247062,
  "total_flags": 1289,
  "total_metric_rows": 16081,
  "scored_rules": {
    "department_coverage": {"target_anomaly_types": ["missing_department", "duplicate_row"], "target_store_days": 325, "flagged_store_days": 325, "true_positives": 325, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 0},
    "department_reconciliation": {"target_anomaly_types": ["integrity_breach"], "target_store_days": 336, "flagged_store_days": 426, "true_positives": 336, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 90},
    "gross_margin_band": {"target_anomaly_types": ["margin_outlier"], "target_store_days": 167, "flagged_store_days": 163, "true_positives": 163, "recall": 0.9760479041916168, "false_positives": 0, "other_injected_store_days": 0}
  },
  "unscored_rules": {
    "revenue_band": {"flagged_store_days": 46, "on_clean_store_days": 31, "on_injected_store_days": 15},
    "labor_pct_band": {"flagged_store_days": 166, "on_clean_store_days": 26, "on_injected_store_days": 140},
    "avg_ticket_band": {"flagged_store_days": 31, "on_clean_store_days": 29, "on_injected_store_days": 2},
    "transactions_band": {"flagged_store_days": 52, "on_clean_store_days": 32, "on_injected_store_days": 20},
    "yoy_comp": {"flagged_store_days": 40, "on_clean_store_days": 23, "on_injected_store_days": 17},
    "revenue_zscore_28d": {"flagged_store_days": 40, "on_clean_store_days": 27, "on_injected_store_days": 13}
  },
  "unlabelled_outlier_store_days": 141,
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
    "global": {"injected_pairs": 820, "matched_pairs": 818, "recall": 0.9975609756097561},
    "by_anomaly_type": {
      "duplicate_row": {"injected": 80, "matched": 80, "recall": 1.0},
      "integrity_breach": {"injected": 326, "matched": 326, "recall": 1.0},
      "margin_outlier": {"injected": 161, "matched": 159, "recall": 0.9875776397515528},
      "missing_department": {"injected": 253, "matched": 253, "recall": 1.0}
    },
    "false_positive_rate": 0.0,
    "false_positives": 0,
    "negative_universe": 15261,
    "flag_rate": 0.07723400286051862,
    "total_flags": 1242,
    "total_metric_rows": 16081,
    "scored_rules": {
      "department_coverage": {"target_anomaly_types": ["missing_department", "duplicate_row"], "target_store_days": 333, "flagged_store_days": 333, "true_positives": 333, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 0},
      "department_reconciliation": {"target_anomaly_types": ["integrity_breach"], "target_store_days": 326, "flagged_store_days": 406, "true_positives": 326, "recall": 1.0, "false_positives": 0, "other_injected_store_days": 80},
      "gross_margin_band": {"target_anomaly_types": ["margin_outlier"], "target_store_days": 161, "flagged_store_days": 159, "true_positives": 159, "recall": 0.9875776397515528, "false_positives": 0, "other_injected_store_days": 0}
    },
    "unscored_rules": {
      "revenue_band": {"flagged_store_days": 26, "on_clean_store_days": 14, "on_injected_store_days": 12},
      "labor_pct_band": {"flagged_store_days": 188, "on_clean_store_days": 38, "on_injected_store_days": 150},
      "avg_ticket_band": {"flagged_store_days": 23, "on_clean_store_days": 22, "on_injected_store_days": 1},
      "transactions_band": {"flagged_store_days": 25, "on_clean_store_days": 11, "on_injected_store_days": 14},
      "yoy_comp": {"flagged_store_days": 37, "on_clean_store_days": 16, "on_injected_store_days": 21},
      "revenue_zscore_28d": {"flagged_store_days": 45, "on_clean_store_days": 31, "on_injected_store_days": 14}
    },
    "unlabelled_outlier_store_days": 120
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

### 4.12 Page summaries and `GET /freshness`

Each `/summary/*` endpoint returns what one portal page shows in one response, over the whole loaded window. Sums are exact; money is rounded to 2 decimals and ratios to 6, half away from zero, once, on the final figure. Margins are weighted by net sales: `sum(net_sales * gross_margin_pct) / sum(net_sales)`. Department figures are computed after dropping exact duplicate rows, and `deduplication.exact_duplicate_rows_dropped` says how many. Every summary carries `freshness`, the same object `/freshness` returns, and `served_from`: `mart` (the ETL's dbt serving mart, the normal case in database mode), `landing` (the same figures computed from the landing tables while the mart is missing, unreadable or behind the latest load) or `fixture` (the bundled files). The figures are the same whichever answered; `served_from` is for operations, not for display. Arrays in the examples are shortened to two items.

Types: `openapi.json` in this repository is the app's OpenAPI document (named schemas for every summary, `FreshnessOut` and `HealthOut`); generate client types from it rather than copying these examples. Snapshots: `python scripts/export_summary_snapshots.py --out <folder>` writes every summary the portal requests, without `freshness`, `served_from` and `data_through`, for replay when the API is not available (see the README).

`GET /freshness`:

```json
{
  "source": "fixture",
  "reason": "not_configured",
  "data_through": "2025-12-31",
  "last_run": null,
  "stale": false,
  "as_of": "2026-12-02T15:00:00.000000Z"
}
```

| Field | Meaning |
|---|---|
| `source` | `database` or `fixture` |
| `reason` | `null` in database mode; `not_configured`, `unreachable`, `error` or `empty` when the files are served |
| `data_through` | latest date in the store daily metrics |
| `last_run` | latest pipeline run `{run_id, status, started_at, finished_at}`, or `null` |
| `stale` | database mode: `data_through` more than 2 days before today's America/Chicago date; always `true` while a configured database is not serving; `false` for files with no database configured |
| `as_of` | when the block was computed |

`GET /summary/dashboard`: totals, the daily trend, the top five stores by sales, flag counts, KPIs for the recent, prior (`pop`) and year-earlier (`yoy`) periods and trade-area totals. `recent` is the latest three complete months; `pop` the three before; `yoy` the same months a year earlier; a comparison that would start before the data is `null`. Each period covers every store that traded in it, so a change from `pop` or `yoy` to `recent` includes stores opened in between, not only same-store growth: label it as whole-chain (for example "all stores, incl. new") and show each period's `store_days` beside it. Department periods follow the same rule. `avg_labor_cost_pct` is the mean of the store-day values. `store_days` (in `totals` and each period) counts the store rows in the window or period: the denominator for a flag rate, which stays right when stores open part-way through. A trade area is listed for each profile with store data, in the display order of the ETL's profiles file (do not sort them yourself): `store_count` is its stores open on the window's last day, and `avg_sales_per_store` adds up each day's sales divided by the profile's stores that traded that day (with the same stores every day this is sales over the store count).

```json
{
  "window": {
    "start": "2024-01-01",
    "end": "2025-12-31"
  },
  "totals": {
    "total_sales": 1317246242.16,
    "total_transactions": 37820905,
    "avg_labor_cost_pct": 0.117558,
    "exception_count": 1289,
    "store_days": 16081
  },
  "severity_counts": {
    "info": 340,
    "warning": 791,
    "critical": 158
  },
  "daily_trend": [
    {
      "date": "2024-01-01",
      "total_sales": 1328709.26,
      "transaction_count": 39029
    },
    {
      "date": "2024-01-02",
      "total_sales": 1376038.17,
      "transaction_count": 40693
    }
  ],
  "top_stores": [
    {
      "store_id": 2,
      "store_name": "Knot Shore - Chesterfield",
      "total_sales": 85310677.48
    },
    {
      "store_id": 13,
      "store_name": "Knot Shore - St. Peters",
      "total_sales": 82241628.21
    }
  ],
  "periods": {
    "recent": {
      "start": "2025-10-01",
      "end": "2025-12-31",
      "total_sales": 192757804.87,
      "total_transactions": 5445964,
      "avg_labor_cost_pct": 0.120763,
      "exception_count": 204,
      "store_days": 2208
    },
    "pop": {
      "start": "2025-07-01",
      "end": "2025-09-30",
      "total_sales": 179140090.48,
      "total_transactions": 5068866,
      "avg_labor_cost_pct": 0.119147,
      "exception_count": 116,
      "store_days": 2132
    },
    "yoy": {
      "start": "2024-10-01",
      "end": "2024-12-31",
      "total_sales": 170744676.93,
      "total_transactions": 4948000,
      "avg_labor_cost_pct": 0.116087,
      "exception_count": 180,
      "store_days": 2018
    }
  },
  "trade_areas": [
    {
      "trade_area_profile": "suburban-family",
      "store_count": 11,
      "total_sales": 772916646.15,
      "avg_sales_per_store": 75361768.45,
      "exception_count": 581
    },
    {
      "trade_area_profile": "urban-dense",
      "store_count": 7,
      "total_sales": 326222733.7,
      "avg_sales_per_store": 49241673.31,
      "exception_count": 332
    }
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

`GET /summary/stores`: every store open by the last date of the data, by `store_id`, with its place (`street`, `subdivision`, `city`, `zip`, `region`), `open_date`, `close_date` and `is_open`. A store that opens later is not listed, and its page is a 404 until the data reaches its opening day; it never enters a total, count or average before then.

```json
{
  "window": {
    "start": "2024-01-01",
    "end": "2025-12-31"
  },
  "stores": [
    {
      "store_id": 1,
      "store_name": "Knot Shore - Kirkwood",
      "trade_area_profile": "suburban-family",
      "total_sales": 73619182.82,
      "total_transactions": 1891066,
      "exception_count": 41,
      "severity_counts": {
        "info": 9,
        "warning": 26,
        "critical": 6
      },
      "street": "Manchester Rd",
      "subdivision": "Kirkwood",
      "city": "Kirkwood",
      "zip": "63122",
      "region": "St. Louis County West",
      "open_date": "2009-04-15",
      "close_date": null,
      "is_open": true
    },
    {
      "store_id": 2,
      "store_name": "Knot Shore - Chesterfield",
      "trade_area_profile": "suburban-family",
      "total_sales": 85310677.48,
      "total_transactions": 2186616,
      "exception_count": 61,
      "severity_counts": {
        "info": 11,
        "warning": 40,
        "critical": 10
      },
      "street": "Chesterfield Airport Rd",
      "subdivision": "Chesterfield Valley",
      "city": "Chesterfield",
      "zip": "63017",
      "region": "St. Louis County West",
      "open_date": "2011-08-22",
      "close_date": null,
      "is_open": true
    }
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

`GET /summary/stores/{store_id}`: the store's latest calendar year (`current_year`) against the year before. `yoy_trend` has one point per date of the current year with the prior year's value for the same month and day (`null` when there is none, including 29 February). `departments` is the current year's mix by `department_id`. `exception_count` and `anomalies` cover every flag for the store, oldest first.

```json
{
  "store": {
    "store_id": 3,
    "store_name": "Knot Shore - Oakville",
    "street": "Telegraph Rd",
    "subdivision": "Oakville",
    "city": "Oakville",
    "zip": "63129",
    "county_fips": "29189",
    "trade_area_profile": "suburban-family",
    "sqft": 42000,
    "open_date": "2013-03-10",
    "base_daily_revenue": 85000.0,
    "close_date": null,
    "region": "St. Louis County South",
    "address": "Telegraph Rd",
    "is_open": true
  },
  "current_year": 2025,
  "prior_year": 2024,
  "current_year_window": {
    "start": "2025-01-01",
    "end": "2025-12-31"
  },
  "totals": {
    "total_sales": 33446585.53,
    "total_transactions": 848344,
    "avg_labor_cost_pct": 0.112491
  },
  "exception_count": 53,
  "yoy_trend": [
    {
      "date": "2025-01-01",
      "total_sales": 80495.28,
      "prior_year_total_sales": 73020.29
    },
    {
      "date": "2025-01-02",
      "total_sales": 83862.68,
      "prior_year_total_sales": 75340.92
    }
  ],
  "departments": [
    {
      "department_id": 1,
      "net_sales": 3945792.41,
      "revenue_share": 0.117972
    },
    {
      "department_id": 2,
      "net_sales": 4728342.66,
      "revenue_share": 0.141369
    }
  ],
  "deduplication": {
    "exact_duplicate_rows_dropped": 3
  },
  "anomalies": [
    {
      "date": "2024-01-04",
      "store_id": 3,
      "rule_id": "avg_ticket_band",
      "actual_value": 35.93223913043478,
      "expected_low": 36.22171,
      "expected_high": 41.75829,
      "distance_from_band": 0.2894708695652213,
      "severity_score": 0.10456667096482712,
      "severity_level": "info"
    },
    {
      "date": "2024-01-13",
      "store_id": 3,
      "rule_id": "gross_margin_band",
      "actual_value": -0.2185,
      "expected_low": -0.11099999999999999,
      "expected_high": 0.591,
      "distance_from_band": 0.10750000000000001,
      "severity_score": 0.3062678062678063,
      "severity_level": "info"
    }
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

`GET /summary/departments`: departments with at least one row, by id. `revenue_share` is the share of all departments' sales.

```json
{
  "window": {
    "start": "2024-01-01",
    "end": "2025-12-31"
  },
  "departments": [
    {
      "department_id": 1,
      "net_sales": 149061890.83,
      "transactions": 4254067,
      "units_sold": 13616815,
      "store_count": 24,
      "gross_margin_pct": 0.453932,
      "revenue_share": 0.113162
    },
    {
      "department_id": 2,
      "net_sales": 177091830.74,
      "transactions": 5038696,
      "units_sold": 9070227,
      "store_count": 24,
      "gross_margin_pct": 0.300186,
      "revenue_share": 0.134441
    }
  ],
  "deduplication": {
    "exact_duplicate_rows_dropped": 90
  },
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

`GET /summary/departments/{department_id}`: `window` is the department's own first and last date, `data_window` the window of all departments, which the periods are derived from. `avg_daily_sales` is net sales over the dates with a row. `by_store` is sorted by sales, largest first. `totals.total_stores` is the number of stores that traded in the data window, not the stores the chain will have.

```json
{
  "department_id": 4,
  "window": {
    "start": "2024-01-01",
    "end": "2025-12-31"
  },
  "data_window": {
    "start": "2024-01-01",
    "end": "2025-12-31"
  },
  "totals": {
    "net_sales": 53889294.57,
    "transactions": 1564440,
    "units_sold": 2502565,
    "gross_margin_pct": 0.525231,
    "avg_daily_sales": 73719.97,
    "revenue_share": 0.040911,
    "store_count": 24,
    "total_stores": 24
  },
  "periods": {
    "recent": {
      "start": "2025-10-01",
      "end": "2025-12-31",
      "net_sales": 8424896.38,
      "transactions": 240692,
      "avg_daily_sales": 91574.96,
      "revenue_share": 0.043707
    },
    "pop": {
      "start": "2025-07-01",
      "end": "2025-09-30",
      "net_sales": 7013304.29,
      "transactions": 200680,
      "avg_daily_sales": 76231.57,
      "revenue_share": 0.03915
    },
    "yoy": {
      "start": "2024-10-01",
      "end": "2024-12-31",
      "net_sales": 7919009.16,
      "transactions": 231993,
      "avg_daily_sales": 86076.19,
      "revenue_share": 0.04638
    }
  },
  "by_store": [
    {
      "store_id": 2,
      "store_name": "Knot Shore - Chesterfield",
      "trade_area_profile": "suburban-family",
      "net_sales": 3416063.11,
      "transactions": 87966
    },
    {
      "store_id": 13,
      "store_name": "Knot Shore - St. Peters",
      "trade_area_profile": "suburban-family",
      "net_sales": 3287853.27,
      "transactions": 84350
    }
  ],
  "daily_trend": [
    {
      "date": "2024-01-01",
      "net_sales": 53354.48
    },
    {
      "date": "2024-01-02",
      "net_sales": 54682.11
    }
  ],
  "deduplication": {
    "exact_duplicate_rows_dropped": 12
  },
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

`GET /summary/exceptions`: optional `start_date` and `end_date` (400 when inverted), `severity` (`info`, `warning` or `critical`; anything else is 422), `rule_id` (a value from `rule_ids`) and `store_id` (an integer), `limit` (1 to 1000, default 1000) and `offset` (0 to 100000, default 0); any other value is 422. Flags newest first (date descending, then `store_id`, `rule_id`), each with its `store_name`; the response holds the `returned` flags after skipping `offset`. `total` is every flag that matches the filters in the range, and `truncated` is `true` when `offset + returned < total`, that is when more flags follow this page. `window`, `severity_counts`, `rule_ids`, `store_ids` and `store_days` cover every flag in the date range, whatever the page and the filters, so filter controls keep all their options. A `rule_id` or `store_id` with no flags gives an empty page (`total` 0, `items` empty), not an error. Filtered and paged requests are not cached. A request without parameters returns the newest 1000 flags, as it always has. To read every flag, request `offset` 0, 1000, 2000 and so on until `truncated` is `false`. `store_days` is the number of store rows (every store) from `window.start` to `window.end`, `null` with no window: divide the range's flag count by it for flags per store-day. The bundled data holds more flags than one page: the default request returns the newest 1000 and says `truncated: true`, so show the page as the newest 1000 of `total`.

```json
{
  "window": {
    "start": "2025-12-01",
    "end": "2025-12-31"
  },
  "total": 67,
  "returned": 67,
  "truncated": false,
  "severity_counts": {
    "info": 27,
    "warning": 33,
    "critical": 7
  },
  "rule_ids": [
    "avg_ticket_band",
    "department_coverage"
  ],
  "store_ids": [
    1,
    2
  ],
  "store_days": 744,
  "items": [
    {
      "date": "2025-12-31",
      "store_id": 6,
      "rule_id": "avg_ticket_band",
      "actual_value": 30.811424134871338,
      "expected_low": 26.728199999999998,
      "expected_high": 30.7518,
      "distance_from_band": 0.05962413487133844,
      "severity_score": 0.029637207909006084,
      "severity_level": "info",
      "store_name": "Knot Shore - Tower Grove"
    },
    {
      "date": "2025-12-29",
      "store_id": 20,
      "rule_id": "department_reconciliation",
      "actual_value": 51140.810000000005,
      "expected_low": 51285.9,
      "expected_high": 51285.9,
      "distance_from_band": 145.0899999999965,
      "severity_score": 1.0,
      "severity_level": "warning",
      "store_name": "Knot Shore - Carondelet"
    }
  ],
  "served_from": "fixture",
  "data_through": "2025-12-31",
  "freshness": {
    "source": "fixture",
    "reason": "not_configured",
    "data_through": "2025-12-31",
    "last_run": null,
    "stale": false,
    "as_of": "2026-12-02T15:00:00.000000Z"
  }
}
```

### 4.13 `GET /metrics`

Prometheus metrics in text format, for scrapers rather than UI clients. It shares the `/metrics` prefix with the macro routes above but is a separate endpoint.

---

### 4.14 Signed-in triage (`/triage/*`)

Not for browser code. The portal's server calls these routes with the signed-in user's Clerk session token as `Authorization: Bearer <token>`; CORS stays GET only and without credentials, so a browser on another origin cannot call them. They answer 404 while the service has triage off. The routes, roles, request bodies and error codes are listed in the README's Triage section, and the shapes are in `openapi.json` (`MeOut`, `TriagedExceptionsOut`, `TriagedExceptionDetailOut`, `TriagedExceptionChangeOut`, `NoteCreatedOut`, `OrphansOut`, `DemoOut`, `DemoCapacityOut`, `TriageErrorOut`). A status change sends the `version` it read; on 409 with `code: stale`, show `current` and let the user decide again. Before the demo sign-up, ask `GET /triage/demo/capacity` (no token): when `available` is false, say the demo is full and create no account. Every triage answer carries `Cache-Control: no-store`.

## 5. Request patterns

- Check `/health` first. `unhealthy` means grocery data cannot be served; `macro_pipeline.status` other than `healthy` means the macro endpoints will fail.
- Prefer the `/summary/*` endpoints: one request per page. Loading a whole grocery dataset through the row endpoints means paging with `limit=200` until `offset + limit >= total`.
- Show `freshness.data_through`, and a stale badge when `freshness.stale` is `true`.
- Ignore unknown fields in responses, so an added optional field does not break the client.

## 6. Data modes

In database mode the grocery endpoints read the ETL's tables in Postgres, which the pipeline is designed to extend by one day per run. Otherwise they read each file from its configured live path, or from the copy bundled with the API when no live path is set. The bundled copies are the ETL's build of the knot-shore chain, the chain the live site serves, for a two-year run of the simulation engine (2024-01-01 to 2025-12-31): synthetic data for ten departments and 24 stores open by the end of 2025 (20 from the start, four opening during the two years), with ten more stores in the store dimension that open later. Response shapes are identical in every mode, and on the same dates so are the values; switching is a server setting and needs no client change. In database mode the summaries come from the ETL's dbt marts, with the landing tables as the fallback; `served_from` says which.
