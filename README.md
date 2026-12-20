# Economic Data API

[![Tests](https://github.com/Caseykelly87/economic-data-api/actions/workflows/test.yml/badge.svg)](https://github.com/Caseykelly87/economic-data-api/actions/workflows/test.yml)

A read-only HTTP API with two independent halves:

- **Grocery side.** Serves the Knot Shore grocery data (store-day metrics, store-day-department metrics, anomaly flags, the store dimension and the detection-quality report) produced by [`economic-data-etl`](https://github.com/Caseykelly87/economic-data-etl). With `DATABASE_URL` set and data in the ETL's landing tables, it reads Postgres and the data grows by one day per pipeline run. Otherwise it serves a two-year copy of the knot-shore chain (2024-01-01 to 2025-12-31) bundled in `app/fixtures/`, and says so. Both sources return identical payloads for the same data. Row endpoints page through the data; summary endpoints give each portal page what it shows in one response. This is the side the portal uses.
- **Macro side.** Serves FRED and BLS economic series from the ETL's Postgres tables. It is optional: without a database the macro endpoints answer 503 and everything else works.

Built with FastAPI, SQLAlchemy 2.0, Pydantic v2 and pandas.

## Where this fits

```
knot-shore-grocery-simulation-engine -> economic-data-etl -> economic-data-api -> knot-shore-portal
sim data generator                      ingestion, detection  this repo            dashboards
```

The client contract, with example payloads for every endpoint, is in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md). The Cloud Run deploy is described in [docs/deploy.md](docs/deploy.md). Test conventions are in [__TESTING_NOTES.md](__TESTING_NOTES.md). The small-data design choices and where they stop holding are in [docs/scale_and_performance.md](docs/scale_and_performance.md).

## Stack

| Layer | Technology |
|---|---|
| Runtime | Python 3.12 (CI and Dockerfile) |
| Web framework | FastAPI 0.165 on Starlette 1.10, served by uvicorn |
| Database access | SQLAlchemy 2.0 (ORM for the macro tables, Core for the grocery tables), psycopg2, read-only |
| Validation | Pydantic v2, pydantic-settings |
| Data files | pandas + pyarrow |
| Observability | structlog, prometheus-fastapi-instrumentator |
| Testing | pytest, pytest-cov, httpx2 (TestClient), ruff, mypy |

Every direct dependency is pinned in `requirements.txt` and `requirements-dev.txt`.

---

## Live service

The API runs on Google Cloud Run at https://economic-data-api-kuxs3i5udq-uc.a.run.app. It is read-only, serves synthetic data and needs no key. It scales to zero when idle, so the first request after a quiet period can take a few seconds. Check it with [/health](https://economic-data-api-kuxs3i5udq-uc.a.run.app/health) and [/freshness](https://economic-data-api-kuxs3i5udq-uc.a.run.app/freshness); the interactive docs are at [/docs](https://economic-data-api-kuxs3i5udq-uc.a.run.app/docs).

## Setup

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

With no configuration at all, the API starts, serves the bundled grocery fixtures, and reports the macro pipeline as `not_configured`. With `DATABASE_URL` pointing at a database the ETL has loaded, it serves that instead. Copy `.env.example` to `.env` to set anything below.

- API: `http://localhost:8000`
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI schema: `http://localhost:8000/openapi.json`

## Configuration

Settings are read from environment variables, or from a `.env` file in the working directory (`app/core/config.py`). Unknown keys in `.env` are ignored.

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | unset | Postgres connection string for both halves. `postgresql://`, `postgres://` and `postgresql+psycopg2://` are accepted; query parameters such as `sslmode` are kept. A value that cannot be parsed counts as unset and is reported once in the log. Never logged or returned. |
| `DB_HOST` | unset | Postgres host for the macro side, used only when `DATABASE_URL` is unset. |
| `DB_PORT` | `5432` | Postgres port. |
| `DB_NAME` | unset | Database name. |
| `DB_USER` | unset | Database user. |
| `DB_PASSWORD` | unset | Database password. Optional, for servers that authenticate without one. |
| `DB_CONNECT_TIMEOUT` | `5` | Seconds to wait for a database connection before failing. |
| `DB_POOL_SIZE` | `2` | Connections kept in the pool. |
| `DB_MAX_OVERFLOW` | `1` | Extra connections allowed above the pool size. |
| `DB_POOL_RECYCLE_SECONDS` | `300` | Connections older than this are replaced. Every checkout is also tested first. |
| `DB_POOL_TIMEOUT` | `10` | Seconds a request waits for a free pooled connection; after that it gets 503 with `Retry-After`. |
| `DB_RETRY_AFTER_SECONDS` | `30` | After a failed database connection, how long the grocery endpoints serve the bundled files before trying the database again. |
| `API_TITLE` | `Economic Data API` | Title in the OpenAPI docs. |
| `API_VERSION` | `1.0.0` | Version in the OpenAPI docs and in `/health`. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (case-insensitive). Anything else means `INFO`. |
| `LOG_FORMAT` | auto | `json` or `console`. Unset or any other value: console when stdout is a terminal, JSON otherwise. |
| `CORS_ORIGINS` | `*` | Comma-separated allowed origins, or `*` for any. A deployment sets the portal's origin. |
| `STORE_METRICS_PATH` | unset | Live `store_daily_metrics.parquet` (file mode only). |
| `DEPARTMENT_METRICS_PATH` | unset | Live `department_daily_metrics.parquet`. |
| `ANOMALY_FLAGS_PATH` | unset | Live `anomaly_flags.parquet`. |
| `DIM_STORES_PATH` | unset | Live `dim_stores.parquet`. |
| `DETECTION_QUALITY_PATH` | unset | Live `detection_quality.json`. |
| `GROCERY_FIXTURES_DIR` | `app/fixtures` | Directory of the bundled copies, relative to the working directory. |
| `TRIAGE_ENABLED` | `false` | Turns on the signed-in `/triage/*` routes; while off they answer 404. |
| `TRIAGE_DATABASE_URL` | unset | Connection string for the `ks_app` role the triage routes use. Never logged or returned. |
| `TRIAGE_POOL_SIZE`, `TRIAGE_MAX_OVERFLOW` | `1`, `1` | The triage routes' own small pool. |
| `TRIAGE_STATEMENT_TIMEOUT_MS` | `5000` | Statement timeout inside each triage transaction. |
| `CLERK_ISSUER` | unset | The Clerk instance's Frontend API URL; a session token's `iss` must equal it. |
| `CLERK_AUTHORIZED_PARTIES` | empty | Comma-separated origins a token may be minted for (its `azp`). |
| `CLERK_JWT_KEY` | unset | The instance's public key as PEM, so tokens are checked without a network call; without it, or after a key rotation, keys come from the issuer's JWKS. |
| `CLERK_CLOCK_SKEW_SECONDS` | `5` | Clock difference allowed on `exp` and `nbf`. |
| `PORT` | `8000` | Port uvicorn binds to. Read by the Dockerfile command only; Cloud Run sets it. |
| `WORKERS` | `1` | uvicorn worker processes. Read by the Dockerfile command only. |

The macro database counts as configured when `DATABASE_URL` is set, or `DB_HOST`, `DB_NAME` and `DB_USER` are all set.

### Grocery data sources

The source is decided on every request:

1. **Database.** `DATABASE_URL` is set and `grocery.store_daily_metrics` has rows. Store, department, flag and store dimension data come from the landing tables the ETL writes (schema in `app/models/grocery.py`). Filters, ordering and pagination run in SQL; ties are broken by `line_no`, the row's position in the ETL's output, so pages match the files exactly. The `/summary/*` endpoints read the ETL's dbt serving marts, one statement per request (see [Page summaries](#page-summaries-marts-landing-tables-files)).
2. **Files.** Anything else: no usable `DATABASE_URL`, a database whose connection fails, missing tables or no rows. `/health` and `/freshness` give the reason (`not_configured`, `unreachable`, `error`, `empty`). `error` means the database answered with an error, such as a missing grant, rather than not answering. After a failed connection the database is left alone for `DB_RETRY_AFTER_SECONDS` before it is tried again.

While `DATABASE_URL` is set and the files stand in for the database, they answer only what they hold: a request whose `end_date` is on or before their last date (2025-12-31) is answered from them with `served_from: fixture`, and anything later, open-ended or undated (`/dim-stores`, the `/summary/*` pages except a dated `/summary/exceptions`) is a 503 with `reason`, the files' `data_through` and `Retry-After`. An outage never reads as zero sales. A request whose connection fails part way follows the same rule. With no database configured the files are the data and answer every request.

A database that is reachable but busy is not a reason to switch: when no pooled connection is free within `DB_POOL_TIMEOUT`, the server cancels a statement (`statement_timeout`), or it refuses the connection because it is starting up or has no slot free, the request gets 503 with `reason: busy` and `Retry-After: 5`, and the next one reads the database again. A mart that is missing or that the API's role cannot read affects only the summaries it serves, which are then computed from the landing tables.

All grocery data sets switch together, so one request never mixes sources. The detection report is always a file. In file mode, each of the five files resolves on its own:

1. If its `*_PATH` variable is set and points at an existing file, that file is used (source `live`).
2. Otherwise the bundled copy in `GROCERY_FIXTURES_DIR` is used (source `fixture`).

So a deployment that sets only some of the paths serves those files live and the rest from fixtures. `/health` reports each file's actual source and an overall `mode`: `live` (all five live), `fixture` (all five bundled) or `mixed`. The startup log line `grocery_data_source` carries the same information and is a warning whenever the mode is not `live`.

Files are cached in memory, keyed on path, modification time and size. When the ETL rewrites a live file at the same path, the next request reads the new contents; no restart is needed.

### Page summaries: marts, landing tables, files

Each `/summary/*` response says what answered it in `served_from`, and how far that source reaches in `data_through` (the row endpoints and `/dashboard-summary` carry the same two fields with `served_from` `landing` or `fixture`; `/dim-stores` sends them as the headers `X-Served-From` and `X-Data-Through`):

1. **`mart`.** In database mode each endpoint reads its serving mart, built by the ETL's dbt project after every load (`marts.dashboard_summary`, `marts.store_summary`, `marts.department_summary`, `marts.exception_list` with `marts.dim_store`), with one statement. The marts hold the finished figures, so the API maps columns to fields and does no arithmetic. The same statement checks that the mart is current: each build of a serving mart writes one row to `marts.mart_builds` with the landing load it reflects, and the mart is current exactly when that equals `max(load_id)` of `grocery.store_daily_metrics` (the ETL's own check, joined to the mart's rows). Every load, of a new date or of an old date again, writes store rows under a new, higher run id, so a mart the last build did not get through (a failing test skips it) is never served as the mart. A database the ETL has not yet built with `marts.mart_builds` (the API deploys first) is judged by the `source_load_id` the earlier release kept on every mart row, at the cost of a second statement until that build.
2. **`landing`.** When the mart is missing (the API can deploy before the first build that creates it), cannot be read (no grant), has an older shape (a column the API reads is missing), or is behind the latest load (the daily job records its run before its dbt build), the same figures are computed with SQL over the landing tables and Python.
3. **`fixture`.** In file mode the same code computes them from the bundled files.

Trade areas are listed in the order of the ETL's profiles file (`config/profiles/trade_area_profiles.csv`: `display_order`, then unlisted profiles alphabetically), the dashboard mart's rule. The order is data: the landing fallback takes it from the dashboard mart's rows (current or not; the read role cannot read the file), and file mode reads `trade_area_profiles.csv` next to the store dimension it serves, else the copy bundled in `app/fixtures/`. A new profile, or a new first one, needs no code change.

Stores count only while they trade, as the ETL's marts count them. The store dimension lists every store of the chain, including stores that open later; a store whose `open_date` is after the last date of the store data is left out of `/dim-stores`, `/summary/stores` and every figure, and its page is a 404 until the data reaches its opening day. A listed store carries `is_open`, false once its `close_date` has passed. A trade area's `store_count` is its stores open on the window's last day, its sales per store add up each day's sales over the stores that traded that day, a department's `total_stores` counts the stores that traded, and `store_days` (dashboard totals and periods, exceptions) counts store rows for a flag rate.

All three give identical figures: sums are exact decimals, and money is rounded to 2 decimals and ratios to 6, half away from zero, once, on the final figure (`app/services/exact.py`). That is the marts' rule, so even an exact half cent, common in an average over two stores, rounds the same way on every path. The parity tests hold the three paths equal.

Mart and file answers are cached in memory per process, keyed on the latest `ops.pipeline_runs` row (id, status, finish time) in database mode and on the files' identity in file mode. A new or finished run is visible on the next request. Landing answers are cached for 60 seconds (`LANDING_TTL_SECONDS`): a newer load changes the key and is seen at once, a mart whose build has finished is served at most a minute later, and a fallback that lasts (before the first build, a missing grant, a failing build) costs one landing computation per summary per minute instead of one per request. The cache holds one entry per summary page (the dashboard, the two indexes, the default exceptions set, and one drilldown per store and per department, counted from the store and department indexes) plus 8, and never fewer than 32 entries; row endpoints and `/summary/exceptions` requests with any parameter (a date, a filter or a page) are not cached.

---

## Endpoints

All endpoints except the signed-in [triage routes](#triage) are `GET`. Paginated endpoints take `limit` (1 to 200, default 50) and `offset` (0 to 100000, default 0) and return `{total, limit, offset, items}`, where `total` is the row count after filters. Dates are `YYYY-MM-DD`. Field-level detail and examples are in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md).

| Path | Source | Filters | Response |
|---|---|---|---|
| `/health` | all | none | Component health, see below |
| `/freshness` | grocery source | none | Source, reason, `data_through`, last pipeline run, `stale` |
| `/health/pipeline` | `ops.pipeline_runs`, `marts.mart_builds`, `ops.dbt_builds`, `ops.dbt_test_results`, landing tables, marts | `runs` (1 to 100, default 30) | Run history, freshness against the target date, each mart's last build, dbt builds and failing tests, row counts; see below |
| `/summary/dashboard` | `marts.dashboard_summary` (fallback: store metrics + flags + stores) | none | Whole-window totals, daily trend, top 5 stores, severity counts, recent / prior / year-earlier KPIs, trade areas |
| `/summary/stores` | `marts.store_summary` (fallback: store metrics + flags + stores) | none | One entry per store open by the last date: place, open and close dates, `is_open`, sales, transactions, flags by severity |
| `/summary/stores/{store_id}` | `marts.store_summary` (fallback: same + department metrics) | none | Latest calendar year against the year before, department mix, every flag for the store; 404 if unknown or not open yet |
| `/summary/departments` | `marts.department_summary` (fallback: department metrics) | none | One entry per department: sales, units, transactions, stores, weighted margin, share |
| `/summary/departments/{department_id}` | `marts.department_summary` (fallback: department metrics + stores) | none | Totals, period KPIs, sales by store, daily trend; 404 if the department has no rows |
| `/summary/exceptions` | `marts.exception_list` + `marts.dim_store` (fallback: flags + stores) | `start_date`, `end_date`, `severity` (`info`, `warning`, `critical`), `rule_id`, `store_id`, `limit` (1 to 1000, default 1000), `offset` (0 to 100000, default 0) | Newest first with store names; one page of the flags that match, `truncated` when more remain after it. Counts and filter values cover the whole date range, so a filter control keeps every option |
| `/store-metrics` | `store_daily_metrics` | `start_date`, `end_date`, `store_id` | Paginated, sorted by `date`, `store_id` |
| `/department-metrics` | `department_daily_metrics` | `start_date`, `end_date`, `store_id`, `department_id` | Paginated, sorted by `date`, `store_id`, `department_id` |
| `/anomalies` | `anomaly_flags` | `start_date`, `end_date`, `store_id`, `severity_level`, `rule_id` | Paginated, sorted by `date`, `store_id`, `rule_id` |
| `/dashboard-summary` | store metrics + anomaly flags | `start_date`, `end_date` (both required) | Totals, top 5 stores, counts for all three severity levels, daily trend |
| `/dim-stores` | `dim_stores` | none | Array of all stores, sorted by `store_id` |
| `/insights/detection-quality` | `detection_quality.json` | none | Detection report (scored and unscored rules) plus a pass/fail verdict for the scored rules |
| `/insights/summary` | `public_analytics.mart_economic_summary` | none | Latest value of every tracked series, sorted by `series_id` |
| `/series` | `raw.dim_series` | none | Paginated, sorted by `series_id` |
| `/series/{series_id}` | `raw.dim_series` + `raw.fact_economic_observations` | `start_date`, `end_date` | One series with all its observations; 404 if unknown |
| `/metrics/inflation` | `public_analytics.mart_inflation` | `start_date`, `end_date`, `series_id` | Array of series with observations and latest value |
| `/metrics/unemployment` | `public_analytics.mart_labor_market` | same | same |
| `/metrics/gdp` | `public_analytics.mart_gdp` | same | same |
| `/metrics` | process | none | Prometheus text format, see [Metrics](#metrics) |
| `/docs`, `/redoc`, `/openapi.json` | FastAPI | none | Interactive and machine-readable docs; the same document is committed as `openapi.json` |

`store_id` and `department_id` accept any positive integer; an id the data does not have returns an empty page. `severity_level` accepts `info`, `warning`, `critical`. `rule_id` accepts the nine rule ids the ETL defines: `revenue_band`, `labor_pct_band`, `avg_ticket_band`, `transactions_band`, `yoy_comp`, `revenue_zscore_28d`, `department_coverage`, `gross_margin_band`, `department_reconciliation`. Some of them may never fire in a given dataset; filtering on one of those returns `total: 0`.

`/insights/detection-quality` serves the ETL's detection report. Its recall and false-positive figures cover only the three rules that have injected anomalies to score against (`department_coverage`, `department_reconciliation`, `gross_margin_band`); the other six rules are reported as unlabelled flag counts. The API adds `contract`, a pass/fail regression floor for those three rules only: recall at least 0.35 and false-positive rate at most 0.10, thresholds copied from the ETL's `scripts/evaluate_detection.py`. It is not a measure of overall detection accuracy, and the payload says so (`contract.covers`, `contract.description`). The report also says the thresholds were derived from the same simulated data (`scope.thresholds_derived_from_this_data`) and states its limits in `scope.limits`. `scope.window` and `scope.training_seed` say which simulated data was scored. The report may also carry a `holdout` block: the same scoring on a second simulation seed the thresholds were not fitted on. It tests against fitting to the specific injected instances; it does not test other anomaly types, rates or magnitude ranges, so it is not proof of general accuracy. The `holdout` block is `null` when the report has none, and `contract` does not use it.

`/department-metrics` rows are not unique on (`date`, `store_id`, `department_id`): the data keeps injected exact duplicate department rows so detection can flag them. The row endpoint serves them as they are. Every summary that sums department rows drops exact duplicates first and reports how many it dropped (`deduplication.exact_duplicate_rows_dropped`); margins in summaries are weighted by net sales. Summary money figures are rounded to 2 decimals and ratios to 6, half away from zero, from exact decimals. Summing department `net_sales` for a store-day with a duplicate overstates it (details in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md#43-get-department-metrics)).

### Triage

The `/triage/*` routes let a signed-in user triage the flags of `marts.exception_list`: acknowledge one, set its status (`open`, `investigating`, `resolved`, `not_an_issue`) and add notes, with an audit trail. They are called by the portal's server with the user's Clerk session token as `Authorization: Bearer`, never by a browser, and are off (404) unless `TRIAGE_ENABLED` is true.

| Method and path | Role | Result |
|---|---|---|
| `GET /triage/me` | any signed-in user | user id and live workspaces with the role in each |
| `GET /triage/exceptions` | viewer | the mart joined to the workspace's triage state; the `/summary/exceptions` filters plus `status`; `limit` 1 to 200 |
| `GET /triage/exceptions/{date}/{store_id}/{rule_id}` | viewer | one flag with its state, notes and audit trail |
| `POST .../acknowledge` | analyst | acknowledges as the user; the first acknowledgement stays |
| `PUT .../status` | analyst | `{status, version}`; 409 `stale` with `current` when someone changed it since `version`; the status it already has changes nothing |
| `POST .../notes` | analyst | `{body}` of 1 to 1,000 characters; 201 |
| `GET /triage/orphans` | viewer | triage rows whose flag the mart no longer holds |
| `GET /triage/demo/capacity` | no token needed | `{available, seats_left}`: whether a demo can start now, asked before the demo sign-up; kept 5 seconds |
| `POST /triage/demo` | signed in, no workspace | a 24 hour analyst sandbox, seeded; 429 `demo_full` with `Retry-After` when 50 are live |

A token is accepted only when it is RS256 with a key id, signed by `CLERK_JWT_KEY` or a key from the issuer's JWKS, within `exp` and `nbf`, issued by `CLERK_ISSUER` and minted for one of `CLERK_AUTHORIZED_PARTIES`; anything else is 401, and the token is never logged. When the JWKS cannot be read, the fetch gives up after 2 seconds and the routes answer 503 at once for the next 30 seconds instead of each waiting for another try. The routes connect as `ks_app` and name the user for one transaction (`set_config('app.user_id', ..., true)`), so the database's row-level security, column grants and triggers decide what each user may read and write, and write the audit rows. Before the triage pool serves, it checks that `ks_app` is not, and cannot act as, a superuser or a `BYPASSRLS` role and owns nothing in the `triage` schema, and answers 503 otherwise. Every triage answer, errors included, carries `Cache-Control: no-store`. Errors carry `detail` and a `code`: `forbidden` (403), `not_found` and `no_workspace` (404), `stale`, `limit_reached` and `already_member` (409), `invalid` (422), `demo_full` (429), `busy` (503).

### Status codes

| Code | When |
|---|---|
| `200` | Success. A filter that matches nothing returns `total: 0`. |
| `400` | `start_date` is after `end_date`, on any endpoint that takes both. |
| `404` | `/series/{series_id}` for an unknown series; `/summary/stores/{id}` and `/summary/departments/{id}` for an unknown store or department. |
| `422` | A query parameter fails validation (bad date, an id below 1, unknown `rule_id`). |
| `500` | Unhandled error. Body is always `{"detail": "An internal server error occurred."}`; details go to the log. |
| `503` | A dependency is missing: a macro endpoint with no database configured or a database that does not answer, or a grocery file that does not exist. `detail` says which, without hosts or paths. Also `/health` when a grocery data set cannot be read or the database is busy (its usual body, with `reason: busy` and `Retry-After: 5`); any grocery endpoint while the database is busy (`reason: busy`, `Retry-After: 5`); and a grocery request past the bundled files' last date while a configured database is not serving (`reason` `unreachable`, `error` or `empty`, with the files' `data_through` and `Retry-After`). |

Every response, including 500s, carries an `X-Request-ID` header, and the CORS headers when the request sends an `Origin` header.

### `/health`

```json
{
  "status": "healthy",
  "version": "1.0.0",
  "grocery_pipeline": {
    "status": "healthy",
    "mode": "database",
    "reason": null,
    "data_through": "2026-12-01",
    "last_run": {"run_id": 42, "status": "succeeded", "started_at": "2026-12-02T11:05:12Z", "finished_at": "2026-12-02T11:06:40Z"},
    "stale": false,
    "datasets": {
      "store_daily_metrics": {"source": "database", "readable": true, "data_through": "2026-12-01"},
      "department_daily_metrics": {"source": "database", "readable": true, "data_through": "2026-12-01"},
      "anomaly_flags": {"source": "database", "readable": true, "data_through": "2026-11-30"},
      "dim_stores": {"source": "database", "readable": true, "data_through": null},
      "detection_quality": {"source": "fixture", "readable": true, "data_through": null}
    },
    "served_from": "mart",
    "marts": {
      "dashboard_summary": {"readable": true, "current": true, "data_through": "2026-12-01"},
      "store_summary": {"readable": true, "current": true, "data_through": "2026-12-01"},
      "department_summary": {"readable": true, "current": true, "data_through": "2026-12-01"},
      "exception_list": {"readable": true, "current": true, "data_through": "2026-11-30"},
      "dim_store": {"readable": true, "current": true, "data_through": null}
    },
    "recent_runs": [
      {"run_id": 42, "status": "succeeded", "macro_status": "skipped", "trigger": "cloud-scheduler", "chain_id": "knot-shore", "started_at": "2026-12-02T11:05:12Z", "finished_at": "2026-12-02T11:06:40Z", "duration_seconds": 88.0, "rows_store": 8, "rows_department": 160, "rows_flags": 2},
      {"run_id": 41, "status": "failed", "macro_status": "failed", "trigger": null, "chain_id": "knot-shore", "started_at": "2026-12-01T11:05:10Z", "finished_at": "2026-12-01T11:06:02Z", "duration_seconds": 52.0, "rows_store": null, "rows_department": null, "rows_flags": null}
    ],
    "on_target": true,
    "target_data_through": "2026-12-01"
  },
  "macro_pipeline": {
    "status": "healthy",
    "last_refresh": {"status": "failed", "run_id": 41, "finished_at": "2026-12-01T11:06:02Z"}
  }
}
```

(An example of the shape; the values are illustrative.)

- `grocery_pipeline.mode` is `database`, or in file mode `live` (all five files live), `fixture` (all bundled) or `mixed`. `reason` says why the files are served when a database is configured: `unreachable`, `error` or `empty`; `not_configured` without `DATABASE_URL`. `busy` means the database is there but did not answer in time: the answer is 503 with `Retry-After`, the same body shape, the database data sets `readable: false`, `served_from` and `marts` null, and the macro half `unavailable` without a second query.
- `data_through` is the latest date in the store daily metrics; `last_run` is the latest row of `ops.pipeline_runs` (null in file mode); `stale` is true in database mode when `data_through` is more than 2 days before today's date in America/Chicago, and always while a configured database is not serving.
- `datasets.*.readable` is a real read: a query in database mode; in file mode the parquet footer or the JSON document is parsed. A missing or truncated file is `false`.
- `grocery_pipeline.status` is `healthy` when every data set is readable, `unavailable` otherwise.
- `grocery_pipeline.marts` (database mode; `null` in file mode) lists each dbt mart the summaries read: `readable` (the role can read it), `current` (its `marts.mart_builds` row names the latest load, so the summaries it serves come from it) and its last date. A mart without a column the summaries read (an earlier build) counts as not readable. `served_from` is `mart` when every mart is current, `landing` when at least one summary falls back to the landing tables, `fixture` in file mode. A mart that cannot be read changes no status: the summaries still answer, from the landing tables.
- `grocery_pipeline.chain_id` is the chain the database holds (`reference-8`, `knot-shore`, ...): the chain of its latest successful run that names one, the ETL's rule. It is `null` in file mode and before any run names a chain.
- `grocery_pipeline.recent_runs` is the last 7 rows of `ops.pipeline_runs`, newest first: `run_id`, `status`, `macro_status`, `trigger`, `chain_id`, `started_at`, `finished_at` (UTC), `duration_seconds` (`null` while the run has not finished), `rows_store`, `rows_department` and `rows_flags`. `trigger` is what started the run, as the platform records it (`cloud-scheduler`, `github-schedule`, `manual` or `compose-rehearsal`) and is `null` for a run started without one and while the database has not been migrated to the ETL's `trigger` column. It is an empty list in file mode and when the run log is missing or cannot be read; neither changes a status.
- `grocery_pipeline.target_data_through` is the date the data should reach now: yesterday in America/Chicago once `ON_TARGET_CUTOFF_LOCAL` (09:00 there, in `app/services/freshness_target.py`) has passed, the day before yesterday until then. `on_target` is true when `data_through` has reached it, `false` when it has not and `null` in file mode. It is separate from `stale`, which allows two days.
- The payload is described in the OpenAPI document by `HealthOut` for both 200 and 503.
- `macro_pipeline.status` is `healthy` (the database answered the last-refresh query, even with an error such as a missing table or grant), `unavailable` (database configured but the query failed; `reason` is `database unreachable`) or `not_configured`.
- `macro_pipeline.last_refresh` is the latest `ops.pipeline_runs` row whose `macro_status` is set and not `skipped`: `{status, run_id, finished_at}`, with `status` the run's `macro_status` (`succeeded` or `failed`) and `finished_at` in UTC. It is `null` when there is no such run, no database answers, or the run log cannot be read. It is information only: a failed refresh changes no status.
- Top-level `status`: `unhealthy` with HTTP 503 when the grocery pipeline is unavailable; otherwise `degraded` when the macro pipeline is `unavailable`; otherwise `healthy`. A database that is not configured does not degrade the status.
- In database mode a call makes three statements: the data state, one for the grocery half and one for the macro half. A database that does not fully match this release (before the ETL's migrations 0004 and 0005 or its first build of `marts.mart_builds`, or a mart without a grant) costs more: the grocery half then reads the landing tables and run log on their own and probes each mart separately, so one unreadable mart does not hide the others.
- The payload contains no filesystem paths, hosts or credentials, and no log line does either: database and file errors are logged by exception type only.

### `/health/pipeline`

The state behind the portal's pipeline health page, read only from what the pipeline already writes. It always answers 200 except while the database is busy (503 with `Retry-After`, as on every grocery endpoint).

- `runs` is the newest rows of `ops.pipeline_runs` (as many as the `runs` parameter asks for, newest first): the fields of `/health`'s `recent_runs` plus `business_date_from` and `business_date_to`, the dates the run loaded (`null` when it loaded no new date). The run log's free-text `detail` column is never returned.
- `run_totals` counts the whole run log: `runs`, `succeeded`, `failed`, `running`, when the oldest run started, when the newest successful run finished, and `failed_since_last_success`.
- `data_through`, `target_data_through`, `on_target` and `stale` mean what they mean on `/health` and `/freshness`; `chain_id` is the chain the database holds.
- `marts` lists each mart the summaries read with `/health`'s `readable`, `current` and `data_through`, plus `source_load_id` and `built_at` from `marts.mart_builds`. That row is written as the model builds, before dbt runs its tests, so it says when a mart was built, not that its tests passed; the tests are in the next two fields.
- `dbt_builds` is the newest 10 rows of `ops.dbt_builds`, newest first: when each dbt build started and finished, `succeeded` or `failed`, the landing load it built from (`load_id`), and its test and model counts by status. The ETL's recorder writes one row after every build of the daily job (revision 0007).
- `dbt_problems` lists the tests of the newest recorded build that did not pass (`error`, then `fail`, then `warn`, each by name): `test_name`, the `model` it tests (`null` for a test over several models), `status` and `failures` (rows that failed it, `null` when the test could not run). dbt's message text is not stored, so none is returned. A build that passed has an empty list.
- Both are `null` in file mode and on a database without the two tables (the ETL before revision 0007); with the tables but no recorded build, both are empty lists.
- `tables` is `count(*)` of every landing table and mart the API reads, with its layer (`landing` or `mart`); `rows` is `null` for a table that cannot be read.
- In file mode there is no run log: `source` is `fixture`, `reason` says why, `runs` is empty and `run_totals`, `marts`, `tables`, `dbt_builds` and `dbt_problems` are `null`.
- A run log from before the ETL's migrations 0004 and 0005 is read with `null` for the columns it lacks, and a database without `marts.mart_builds` gives `null` build times.
- The default request (no `runs`, or `runs=30`) is cached in the process for 60 seconds per data token (the latest run and data date): a mart's build row is written after its run finishes, so the token alone would not show it. Other values of `runs` are read each time, so they cannot push the summaries out of the cache.

---

## Logging

Logs are structured with [structlog](https://www.structlog.org/) and written to stdout: colored text in a terminal, one JSON object per line otherwise (`LOG_FORMAT` overrides). Every line carries `level` and `timestamp`; lines emitted during a request also carry `request_id`. Lines from stdlib loggers (uvicorn, sqlalchemy, httpx) carry `logger` with the logger's name. SQLAlchemy is quieted to warnings and uvicorn's access log is silenced, because the middleware writes its own line per request:

```json
{"method": "GET", "path": "/store-metrics", "status_code": 200, "duration_ms": 13.8, "event": "request_handled", "request_id": "2793173a-9cb9-41ec-8bae-eb9cd6140dec", "level": "info", "timestamp": "2026-11-28T23:03:35.646929Z"}
```

### Request correlation

The middleware accepts an incoming `X-Request-ID` only if it is a lowercase canonical UUID (36 characters); anything else is replaced with a new UUID and not logged. The id is bound to every log line of the request and echoed on the response. A request that fails with an unhandled exception logs `unhandled_exception` with the exception type, its message with URLs, credentials, addresses, paths and host names masked, the stack frames (`stack`) and the same `request_id`, then `request_handled` with `status_code: 500`.

## Metrics

`/metrics` serves Prometheus text format.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `http_requests_total` | Counter | `method`, `handler`, `status` | From prometheus-fastapi-instrumentator |
| `http_request_duration_seconds` | Histogram | `method`, `handler` | From the instrumentator |
| `grocery_data_source_total` | Counter | `source` | One per grocery request, detection report included; `source` is `database`, or for the files the mode (`live`, `fixture` or `mixed`); the detection report counts under its own file's source |
| `service_call_total` | Counter | `service` | One per grocery service call (`get_store_metrics`, `get_anomalies`, `get_dashboard_summary`, `get_department_metrics`, `get_dim_stores`, `get_detection_quality`) |

The counters live in the default `prometheus_client` registry, which is per process. With `WORKERS` above 1 each scrape sees one worker's numbers; multiprocess mode is not set up.

## Security and limits

This is a demo service over synthetic data. The public routes are read-only, with no authentication and no rate limiting; the triage routes need a session token and leave every permission to the database's row-level security (see [Triage](#triage)). `CORS_ORIGINS` defaults to `*` (the deploy workflow sets the portal's origin); `/metrics` and `/docs` are public. The abuse controls are the page cap (200 rows), the offset cap (100000) and the request-id validation. The macro side uses SQLAlchemy bound parameters throughout. A deployment exposed to the internet should restrict `CORS_ORIGINS` and keep `/metrics` behind a proxy or private network.

Known ceilings: `/series/{series_id}` and `/metrics/*` return the full history in one response, and `/series/{series_id}` filters dates in Python because `raw.fact_economic_observations.date` is stored as text upstream. Clients that need a whole grocery dataset have to page through it 200 rows at a time; the summary endpoints exist so that the portal does not. `/summary/exceptions` returns at most 1000 flags per request; `limit` and `offset` page through the rest. The test suite uses Starlette's TestClient over `httpx2`, the client Starlette 1.10 recommends.

---

## Testing

```bash
ruff check app scripts tests
mypy
python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90
```

These are the checks CI runs (`.github/workflows/test.yml`, Python 3.12), followed by `pip-audit -r requirements.txt -r requirements-dev.txt`, which fails on any advisory not listed with its reason in `.github/audit-allowlist.txt`. `mypy` reads `mypy.ini` and checks `app` and `scripts`. The suite needs no network, and no database unless you opt in:

- Route tests override the database dependency with a mock and, for the macro routes, patch the service.
- `tests/test_economic_service.py` runs the real macro queries against an in-memory SQLite database with the `raw` and `public_analytics` schemas attached.
- The grocery tests run against the bundled fixtures, or against files written to a temporary directory. The summary tests recompute every figure from the parquet files with pandas.
- `tests/test_etl_contract.py` pins the bundled fixtures by SHA-256 and asserts values read off them.
- `tests/test_etl_constants_contract.py` checks the rule ids, severity levels, response columns and detection thresholds against `tests/contracts/etl_contract.json`.
- `tests/test_grocery_read_models.py` compares the grocery read models with a pinned copy of the ETL's schema document and mart contracts (`tests/contracts/etl_database_schema.md`).
- `tests/test_openapi.py` fails when the committed `openapi.json` differs from the app.
- `tests/test_summary_snapshots.py` covers the snapshot export (see [Summary snapshots](#summary-snapshots)).
- `tests/integration/` runs against a real PostgreSQL database: the macro service and routes, and the grocery side with the bundled files loaded into the landing tables and the ETL's marts for the same window loaded from `tests/fixtures/marts/`. The grocery tests assert that every row endpoint returns the same payload from the database as from the files, and that every summary request the portal makes returns the same figures from the mart, the landing tables and the files. They also cover a missing, unreadable, older-shaped or stale mart, an empty or missing database, data after 2025 and cache invalidation by a new run. These tests are skipped unless `TEST_DATABASE_URL` is set.

### Running the PostgreSQL tests

Point `TEST_DATABASE_URL` at a throwaway database. The tests create the schemas and tables from the models, empty or reload them around tests and drop the tables at the end, so the database name must end in `_test` or start with `test_`, or the tests skip themselves.

```bash
docker run --rm -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=economic_test postgres:16-alpine
export TEST_DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/economic_test
python -m pytest -q tests/integration
```

CI runs them against a `postgres:16` service container. `tests/integration/test_triage_postgres.py` also creates the roles `ks_reader` and `ks_app` (with a login, for the triage pool) and the ETL's triage schema from `tests/contracts/triage_schema.sql`, so its role needs `CREATEROLE`, or to be a superuser as in CI. Refresh that file from the ETL's `migrations/versions/0008_triage.py` when the revision changes.

### Checking the ETL contract

`tests/contracts/etl_contract.json` records every constant the API copies from the ETL, with the ETL file and commit it came from, and section 2 of `tests/contracts/etl_database_schema.md` lists the columns and types of every mart the API reads. With an ETL checkout next to this repo:

```bash
python scripts/check_etl_contract.py ../economic-data-etl
```

It prints one line per constant and per mart (compared with the dbt contracts in the ETL's `warehouse/models/marts/*.yml`) and one for the bundled fixtures (the SHA-256 of the detection rules of the chain they hold, `config/chains/knot-shore/detection_rules.yaml`, as LF text: a refit there means the fixtures must be rebuilt), and exits 1 if any differ.

### Refreshing the captured marts

`tests/fixtures/marts/` holds the ETL's marts for the frozen window of the bundled chain (knot-shore), one parquet file per mart, and a manifest with the ETL commit, the chain and each file's SHA-256. After a change to the marts, build them with the ETL against a scratch database (in its checkout: `alembic upgrade head`, `python -m src.grocery_cli backfill --sim-output-root <knot-shore sim tree> --start 2024-01-01 --end 2025-12-31`, then `python run_dbt.py build` in `warehouse/`; the sim tree comes from the simulator's `knot-shore init --chain knot-shore --seed 42 --output <tree>` and `knot-shore backfill --chain knot-shore --seed 42 --output <tree> --start-date 2024-01-01 --days 731`), then here:

```bash
DATABASE_URL=<that database> python scripts/capture_mart_fixtures.py --etl-commit <ETL commit>
```

### OpenAPI document

`openapi.json` is the app's OpenAPI document, committed so that clients (the portal) generate their types from it. After changing a response model:

```bash
python scripts/export_openapi.py           # rewrite openapi.json
python scripts/export_openapi.py --check   # what CI runs: exit 1 if it is out of date
```

### Summary snapshots

The portal's offline mode replays captured `/summary/*` responses. To write them:

```bash
python scripts/export_summary_snapshots.py --out <folder>
```

It runs the app in-process on the bundled files (it ignores `DATABASE_URL` and the `*_PATH` settings) and writes every request the portal makes (dashboard, stores, each store, departments, each department, exceptions; the ids come from the stores and departments responses) under `<folder>/summary/`, without the `freshness` block and `served_from`, with sorted keys, plus `<folder>/manifest.json` with each file's request, size and SHA-256. Two runs write identical bytes, and a database holding the same data gives the same files: `--base-url http://<api>` reads a running API instead, and `--check` compares a folder with a fresh export (exit 1 on any difference).

### Refreshing the bundled fixtures

The files in `app/fixtures/` are the knot-shore chain's frozen window (2024-01-01 to 2025-12-31), the chain the live site serves, so fixture mode shows the same stores as the site it stands in for. They are what the ETL's `scripts/build_canonical_fixtures.py` writes for that chain: run it with `--sim-output-root <knot-shore seed 42 tree> --rules-path config/chains/knot-shore/detection_rules.yaml --training-seed 42 --holdout-sim-output-root <seed 43 tree> --holdout-seed 43` (the full command is with the hashes in `tests/test_etl_contract.py`). The ETL's own `data/processed/canonical/` holds the reference-8 chain, its regression baseline, and is not bundled here. To refresh them, copy the five files over and update `EXPECTED_FIXTURE_SHA256` in `tests/test_etl_contract.py` with the values from:

```bash
python -c "import hashlib,pathlib; [print(p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(pathlib.Path('app/fixtures').iterdir())]"
```

Row and column counts of the current fixtures:

```bash
python -c "import pandas as pd,pathlib; [print(p.name, pd.read_parquet(p).shape) for p in sorted(pathlib.Path('app/fixtures').glob('*.parquet'))]"
```

---

## Deployment

The `Dockerfile` builds one image on `python:3.12-slim`: the pinned dependencies (wheels only) are installed into a virtual environment in a builder stage and copied into a runtime stage that runs as a non-root user (uid 1000), logs JSON, listens on `$PORT` and has a `HEALTHCHECK` that calls `/health`. The image includes `app/fixtures/`, so the grocery endpoints work as soon as the container starts.

```bash
docker build -t economic-data-api .
docker run -p 8000:8000 economic-data-api                      # bundled fixtures
docker run -p 8000:8000 -e DATABASE_URL='postgresql://<user>:<password>@<host>/<db>?sslmode=require' \
    economic-data-api                                          # the ETL's database
```

`PORT` and `WORKERS` set the uvicorn port and worker count inside the container. File mode with live paths still works: mount a directory of the ETL's files and set the `*_PATH` variables.

The repository deploys to Cloud Run (min 0, max 1 instances, concurrency 8) from GitHub Actions with workload identity federation, reading `DATABASE_URL` from Secret Manager at the version the repository variable `DATABASE_URL_SECRET_VERSION` names (`latest` until it is set). Only pushes to this repository's `main` deploy. Each deploy creates a revision with no traffic, requires its `/health` to answer 200 with `mode: database` (`served_from` `mart` or `landing`, never the files), and only then moves traffic to it; a failed check leaves traffic where it was. The workflow does nothing until its repository variables are set; [docs/deploy.md](docs/deploy.md) lists them, the roles each account needs, the one-time setup and the database role (grants, default privileges, `statement_timeout`).

### Smoke test

`docker-compose.smoke.yml` starts the image next to a throwaway `postgres:16-alpine` seeded by `scripts/smoke_init.sql` with empty macro tables and empty grocery landing tables, so the grocery endpoints serve the bundled files. `scripts/smoke_init.sql` is generated from the models by `scripts/generate_smoke_sql.py`, and a test fails when the committed file is out of date. `scripts/smoke_test_container.sh` builds the image, brings the stack up, polls `/health`, checks `/health`, `/metrics/inflation` and `/anomalies?limit=1`, and tears the stack down. With `API_URL=http://host:port` set it only runs the checks against that URL. The smoke test is not part of CI.

---

## Layout

```
app/
  main.py                   app, request middleware, CORS, /metrics, /health, error handlers
  core/
    auth.py                 session token checks and the triage switch
    config.py               settings, DATABASE_URL normalisation, per-file grocery path resolution
    errors.py               ServiceUnavailableError (rendered as 503)
    logging_config.py       structlog setup and stdlib bridge
    metrics.py              custom Prometheus counters
  api/
    dates.py                shared start/end date check
    responses.py            the 503 response declared on the grocery routes
    routes/                 one module per router: anomalies, dashboard, department_metrics,
                            dim_stores, insights, metrics, series, store_metrics, summaries, triage
  db/session.py             lazy engine and pool settings, get_db and get_optional_db dependencies
  db/triage_session.py      the triage pool as ks_app and the one transaction per request
  models/
    economic.py             ORM models for raw.* and public_analytics.* (read-only)
    grocery.py              read models for the grocery landing tables, ops.pipeline_runs, the marts
  schemas/                  Pydantic response models: economic, grocery, health, insights, summaries, triage
  services/
    economic.py             macro queries
    grocery.py              row endpoints and /dashboard-summary
    grocery_source.py       per-request choice of database or files, the fallback and its 503
    grocery_repository.py   the same reads from the database (SQL) and from the files (pandas)
    grocery_files.py        cached parquet readers and the file probe
    summaries.py            page summaries (mart, then landing tables or files) and the freshness block
    mart_summaries.py       one statement per summary against its dbt mart, and the marts' health
    exact.py                exact decimal sums, divisions and half-away-from-zero rounding
    periods.py              recent / prior / year-earlier comparison periods
    response_cache.py       in-process summary cache keyed on the data token
    health.py               the grocery half of /health, including the run history
    pipeline_health.py      /health/pipeline: run log, mart builds, dbt results, row counts
    freshness_target.py     the date the data should reach, from the clock
    insights.py             detection-quality report and verdict
    triage.py               triage reads and writes, and database refusals mapped to HTTP
  fixtures/                 the knot-shore chain's frozen window, built by the ETL
docs/
  deploy.md                 Cloud Run deploy: variables, secret, service settings
  scale_and_performance.md
scripts/
  check_etl_contract.py     compare the pinned ETL constants and mart columns with an ETL checkout
  capture_mart_fixtures.py  copy the ETL's marts for the frozen window into tests/fixtures/marts
  export_openapi.py         write or check openapi.json
  export_summary_snapshots.py  write or check the /summary/* snapshot files for the portal
  inspect_schema.py         print the schemas and macro table columns of the configured database
  generate_smoke_sql.py     writes smoke_init.sql from the models
  smoke_init.sql            empty tables for the smoke stack (generated)
  smoke_test_container.sh   container smoke test
tests/                      pytest suite; contracts/ holds the pinned ETL constants and schema
                            and the ETL's triage schema (triage_schema.sql),
                            fixtures/marts/ the ETL's marts for the frozen window,
                            integration/ needs PostgreSQL
openapi.json                the OpenAPI document clients generate types from (generated)
mypy.ini                    type-check settings
```

## How this was built

I built this project with AI coding assistance. I set the direction, made the design decisions and am responsible for the result.

## Related repositories

- [`Knot-shore-grocery-simulation-engine`](https://github.com/Caseykelly87/Knot-shore-grocery-simulation-engine) generates the daily store data the ETL ingests.
- [`economic-data-etl`](https://github.com/Caseykelly87/economic-data-etl) builds the knot-shore files bundled here, owns the grocery and macro tables this API reads, and loads them.
- [`knot-shore-portal`](https://github.com/Caseykelly87/knot-shore-portal) is the Next.js portal that calls this API.
