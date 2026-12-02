# Economic Data API

[![Tests](https://github.com/Caseykelly87/economic-data-api/actions/workflows/test.yml/badge.svg)](https://github.com/Caseykelly87/economic-data-api/actions/workflows/test.yml)

A read-only HTTP API with two independent halves:

- **Grocery side.** Serves the Knot Shore grocery data (store-day metrics, store-day-department metrics, anomaly flags, the store dimension and the detection-quality report) from files produced by [`economic-data-etl`](https://github.com/Caseykelly87/economic-data-etl). Each file is read from a configured live path, or from a copy bundled in `app/fixtures/` when no live path is set. This is the side the portal uses.
- **Macro side.** Serves FRED and BLS economic series from the ETL's Postgres tables. It is optional: without database settings the macro endpoints answer 503 and everything else works.

Built with FastAPI, SQLAlchemy 2.0, Pydantic v2 and pandas.

## Where this fits

```
knot-shore-grocery-simulation-engine -> economic-data-etl -> economic-data-api -> knot-shore-portal
sim data generator                      ingestion, detection  this repo            dashboards
```

The client contract, with example payloads for every endpoint, is in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md). Test conventions are in [__TESTING_NOTES.md](__TESTING_NOTES.md). The small-data design choices and where they stop holding are in [docs/scale_and_performance.md](docs/scale_and_performance.md).

## Stack

| Layer | Technology |
|---|---|
| Runtime | Python 3.12 (CI and Dockerfile) |
| Web framework | FastAPI 0.165 on Starlette 1.10, served by uvicorn |
| Database access | SQLAlchemy 2.0 ORM, psycopg2 (read-only) |
| Validation | Pydantic v2, pydantic-settings |
| Data files | pandas + pyarrow |
| Observability | structlog, prometheus-fastapi-instrumentator |
| Testing | pytest, pytest-cov, httpx2 (TestClient), ruff, mypy |

Every direct dependency is pinned in `requirements.txt` and `requirements-dev.txt`.

---

## Setup

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload
```

With no configuration at all, the API starts, serves the bundled grocery fixtures, and reports the macro pipeline as `not_configured`. Copy `.env.example` to `.env` to set anything below.

- API: `http://localhost:8000`
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI schema: `http://localhost:8000/openapi.json`

## Configuration

Settings are read from environment variables, or from a `.env` file in the working directory (`app/core/config.py`). Unknown keys in `.env` are ignored.

| Variable | Default | Description |
|---|---|---|
| `DB_HOST` | unset | Postgres host for the macro side. |
| `DB_PORT` | `5432` | Postgres port. |
| `DB_NAME` | unset | Database name. |
| `DB_USER` | unset | Database user. |
| `DB_PASSWORD` | unset | Database password. Optional, for servers that authenticate without one. |
| `DB_CONNECT_TIMEOUT` | `3` | Seconds to wait for a database connection before failing. |
| `API_TITLE` | `Economic Data API` | Title in the OpenAPI docs. |
| `API_VERSION` | `1.0.0` | Version in the OpenAPI docs and in `/health`. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (case-insensitive). Anything else means `INFO`. |
| `LOG_FORMAT` | auto | `json` or `console`. Unset or any other value: console when stdout is a terminal, JSON otherwise. |
| `CORS_ORIGINS` | `*` | Comma-separated allowed origins, or `*` for any. |
| `STORE_METRICS_PATH` | unset | Live `store_daily_metrics.parquet`. |
| `DEPARTMENT_METRICS_PATH` | unset | Live `department_daily_metrics.parquet`. |
| `ANOMALY_FLAGS_PATH` | unset | Live `anomaly_flags.parquet`. |
| `DIM_STORES_PATH` | unset | Live `dim_stores.parquet`. |
| `DETECTION_QUALITY_PATH` | unset | Live `detection_quality.json`. |
| `GROCERY_FIXTURES_DIR` | `app/fixtures` | Directory of the bundled copies, relative to the working directory. |
| `PORT` | `8000` | Port uvicorn binds to. Read by the Dockerfile command only. |
| `WORKERS` | `1` | uvicorn worker processes. Read by the Dockerfile command only. |

The macro database counts as configured when `DB_HOST`, `DB_NAME` and `DB_USER` are all set.

### Grocery data sources

Each of the five grocery files resolves on its own, on every request:

1. If its `*_PATH` variable is set and points at an existing file, that file is used (source `live`).
2. Otherwise the bundled copy in `GROCERY_FIXTURES_DIR` is used (source `fixture`).

So a deployment that sets only some of the paths serves those files live and the rest from fixtures. `/health` reports each file's actual source and an overall `mode`: `live` (all five live), `fixture` (all five bundled) or `mixed`. The startup log line `grocery_data_source` carries the same information and is a warning whenever the mode is not `live`.

Files are cached in memory, keyed on path, modification time and size. When the ETL rewrites a live file at the same path, the next request reads the new contents; no restart is needed.

---

## Endpoints

All endpoints are `GET`. Paginated endpoints take `limit` (1 to 200, default 50) and `offset` (0 to 100000, default 0) and return `{total, limit, offset, items}`, where `total` is the row count after filters. Dates are `YYYY-MM-DD`. Field-level detail and examples are in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md).

| Path | Source | Filters | Response |
|---|---|---|---|
| `/health` | all | none | Component health, see below |
| `/store-metrics` | `store_daily_metrics` | `start_date`, `end_date`, `store_id` (1-8) | Paginated, sorted by `date`, `store_id` |
| `/department-metrics` | `department_daily_metrics` | `start_date`, `end_date`, `store_id` (1-8), `department_id` (1-10) | Paginated, sorted by `date`, `store_id`, `department_id` |
| `/anomalies` | `anomaly_flags` | `start_date`, `end_date`, `store_id` (1-8), `severity_level`, `rule_id` | Paginated, sorted by `date`, `store_id`, `rule_id` |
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
| `/docs`, `/redoc`, `/openapi.json` | FastAPI | none | Interactive and machine-readable docs |

`severity_level` accepts `info`, `warning`, `critical`. `rule_id` accepts the nine rule ids the ETL defines: `revenue_band`, `labor_pct_band`, `avg_ticket_band`, `transactions_band`, `yoy_comp`, `revenue_zscore_28d`, `department_coverage`, `gross_margin_band`, `department_reconciliation`. Some of them may never fire in a given dataset; filtering on one of those returns `total: 0`.

`/insights/detection-quality` serves the ETL's detection report. Its recall and false-positive figures cover only the three rules that have injected anomalies to score against (`department_coverage`, `department_reconciliation`, `gross_margin_band`); the other six rules are reported as unlabelled flag counts. The API adds `contract`, a pass/fail regression floor for those three rules only: recall at least 0.35 and false-positive rate at most 0.10, thresholds copied from the ETL's `scripts/evaluate_detection.py`. It is not a measure of overall detection accuracy, and the payload says so (`contract.covers`, `contract.description`). The report also says the thresholds were derived from the same simulated data (`scope.thresholds_derived_from_this_data`) and states its limits in `scope.limits`. `scope.window` and `scope.training_seed` say which simulated data was scored. The report may also carry a `holdout` block: the same scoring on a second simulation seed the thresholds were not fitted on. It tests against fitting to the specific injected instances; it does not test other anomaly types, rates or magnitude ranges, so it is not proof of general accuracy. The `holdout` block is `null` when the report has none, and `contract` does not use it.

`/department-metrics` rows are not unique on (`date`, `store_id`, `department_id`): the canonical data keeps injected exact duplicate department rows so detection can flag them. The API serves them as they are and computes nothing from department rows; `/dashboard-summary` totals come from the store-day file. Summing department `net_sales` for a store-day with a duplicate overstates it (details in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md#43-get-department-metrics)).

### Status codes

| Code | When |
|---|---|
| `200` | Success. A filter that matches nothing returns `total: 0`. |
| `400` | `start_date` is after `end_date`, on any endpoint that takes both. |
| `404` | `/series/{series_id}` for an unknown series. |
| `422` | A query parameter fails validation (bad date, out-of-range id, unknown `rule_id`). |
| `500` | Unhandled error. Body is always `{"detail": "An internal server error occurred."}`; details go to the log. |
| `503` | A dependency is missing: a macro endpoint with no database configured, or a grocery file that does not exist. `detail` says which. Also `/health` when any grocery file cannot be read. |

Every response, including 500s, carries an `X-Request-ID` header, and the CORS headers when the request sends an `Origin` header.

### `/health`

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

- `grocery_pipeline.files.*.readable` is a real read: the parquet footer is parsed, the JSON document is parsed. A missing or truncated file is `false`.
- `grocery_pipeline.status` is `healthy` when all five files are readable, `unavailable` otherwise.
- `macro_pipeline.status` is `healthy` (a `SELECT 1` succeeded), `unavailable` (database configured but the query failed; `reason` is `database unreachable`) or `not_configured`.
- Top-level `status`: `unhealthy` with HTTP 503 when the grocery pipeline is unavailable; otherwise `degraded` when the macro pipeline is `unavailable`; otherwise `healthy`. A database that is not configured does not degrade the status.
- The payload contains no filesystem paths.

---

## Logging

Logs are structured with [structlog](https://www.structlog.org/) and written to stdout: colored text in a terminal, one JSON object per line otherwise (`LOG_FORMAT` overrides). Every line carries `level` and `timestamp`; lines emitted during a request also carry `request_id`. Lines from stdlib loggers (uvicorn, sqlalchemy, httpx) carry `logger` with the logger's name. SQLAlchemy is quieted to warnings and uvicorn's access log is silenced, because the middleware writes its own line per request:

```json
{"method": "GET", "path": "/store-metrics", "status_code": 200, "duration_ms": 13.8, "event": "request_handled", "request_id": "2793173a-9cb9-41ec-8bae-eb9cd6140dec", "level": "info", "timestamp": "2026-11-28T23:03:35.646929Z"}
```

### Request correlation

The middleware accepts an incoming `X-Request-ID` only if it is a lowercase canonical UUID (36 characters); anything else is replaced with a new UUID and not logged. The id is bound to every log line of the request and echoed on the response. A request that fails with an unhandled exception logs `unhandled_exception` with the traceback and the same `request_id`, then `request_handled` with `status_code: 500`.

## Metrics

`/metrics` serves Prometheus text format.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `http_requests_total` | Counter | `method`, `handler`, `status` | From prometheus-fastapi-instrumentator |
| `http_request_duration_seconds` | Histogram | `method`, `handler` | From the instrumentator |
| `http_requests_inprogress` | Gauge | `method`, `handler` | From the instrumentator |
| `grocery_data_source_total` | Counter | `source` | One per grocery request, detection report included; `source` is `database`, or for the files the mode (`live`, `fixture` or `mixed`); the detection report counts under its own file's source |
| `service_call_total` | Counter | `service` | One per grocery service call (`get_store_metrics`, `get_anomalies`, `get_dashboard_summary`, `get_department_metrics`, `get_dim_stores`, `get_detection_quality`) |

The counters live in the default `prometheus_client` registry, which is per process. With `WORKERS` above 1 each scrape sees one worker's numbers; multiprocess mode is not set up.

## Security and limits

This is a read-only demo service over synthetic data. There is no authentication and no rate limiting; `CORS_ORIGINS` defaults to `*`; `/metrics` and `/docs` are public. The abuse controls are the page cap (200 rows), the offset cap (100000) and the request-id validation. The macro side uses SQLAlchemy bound parameters throughout. A deployment exposed to the internet should restrict `CORS_ORIGINS` and keep `/metrics` behind a proxy or private network.

Known ceilings: `/series/{series_id}` and `/metrics/*` return the full history in one response, and `/series/{series_id}` filters dates in Python because `raw.fact_economic_observations.date` is stored as text upstream. Clients that need a whole grocery dataset have to page through it 200 rows at a time. The test suite uses Starlette's TestClient over `httpx2`, the client Starlette 1.10 recommends.

---

## Testing

```bash
ruff check app scripts tests
mypy
python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90
```

These are the checks CI runs (`.github/workflows/test.yml`, Python 3.12). `mypy` reads `mypy.ini` and checks `app` and `scripts`. The suite needs no network, and no database unless you opt in:

- Route tests override the database dependency with a mock and, for the macro routes, patch the service.
- `tests/test_economic_service.py` runs the real macro queries against an in-memory SQLite database with the `raw` and `public_analytics` schemas attached.
- The grocery tests run against the bundled fixtures, or against files written to a temporary directory.
- `tests/test_etl_contract.py` pins the bundled fixtures by SHA-256 and asserts values read off them.
- `tests/test_etl_constants_contract.py` checks the rule ids, severity levels, response columns and detection thresholds against `tests/contracts/etl_contract.json`.
- `tests/integration/` runs the macro service and routes against a real PostgreSQL database. These tests are skipped unless `TEST_DATABASE_URL` is set.

### Running the PostgreSQL tests

Point `TEST_DATABASE_URL` at a throwaway database. The tests create the schemas and tables from the models, empty them before each test and drop the tables at the end, so the database name must end in `_test` or start with `test_`, or the tests skip themselves.

```bash
docker run --rm -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=economic_test postgres:16-alpine
export TEST_DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/economic_test
python -m pytest -q tests/integration
```

CI runs them against a `postgres:16` service container.

### Checking the ETL contract

`tests/contracts/etl_contract.json` records every constant the API copies from the ETL, with the ETL file and commit it came from. With an ETL checkout next to this repo:

```bash
python scripts/check_etl_contract.py ../economic-data-etl
```

It prints one line per constant and exits 1 if any differ.

### Refreshing the bundled fixtures

The files in `app/fixtures/` are copies of `data/processed/canonical/` in `economic-data-etl`. To refresh them, copy the five files over and update `EXPECTED_FIXTURE_SHA256` in `tests/test_etl_contract.py` with the values from:

```bash
python -c "import hashlib,pathlib; [print(p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(pathlib.Path('app/fixtures').iterdir())]"
```

Row and column counts of the current fixtures:

```bash
python -c "import pandas as pd,pathlib; [print(p.name, pd.read_parquet(p).shape) for p in sorted(pathlib.Path('app/fixtures').glob('*.parquet'))]"
```

---

## Deployment

The `Dockerfile` builds a two-stage image on `python:3.12-slim`: dependencies are installed into a virtual environment in a builder stage and copied into a runtime stage that runs as a non-root user (uid 1000), with a `HEALTHCHECK` that calls `/health`. The image includes `app/fixtures/`, so the grocery endpoints work as soon as the container starts.

```bash
docker build -t economic-data-api .
docker run -p 8000:8000 economic-data-api                      # grocery only, bundled fixtures
docker run -p 8000:8000 \
    -v /path/to/canonical:/data/canonical:ro \
    -e STORE_METRICS_PATH=/data/canonical/store_daily_metrics.parquet \
    -e DEPARTMENT_METRICS_PATH=/data/canonical/department_daily_metrics.parquet \
    -e ANOMALY_FLAGS_PATH=/data/canonical/anomaly_flags.parquet \
    -e DIM_STORES_PATH=/data/canonical/dim_stores.parquet \
    -e DETECTION_QUALITY_PATH=/data/canonical/detection_quality.json \
    -e DB_HOST=<host> -e DB_NAME=<db> -e DB_USER=<user> -e DB_PASSWORD=<password> \
    economic-data-api                                          # live files and macro database
```

`PORT` and `WORKERS` set the uvicorn port and worker count inside the container.

### Smoke test

`docker-compose.smoke.yml` starts the image next to a throwaway `postgres:16-alpine` seeded by `scripts/smoke_init.sql` with empty macro tables and empty grocery landing tables, so the grocery endpoints serve the bundled files. `scripts/smoke_init.sql` is generated from the models by `scripts/generate_smoke_sql.py`, and a test fails when the committed file is out of date. `scripts/smoke_test_container.sh` builds the image, brings the stack up, polls `/health`, checks `/health`, `/metrics/inflation` and `/anomalies?limit=1`, and tears the stack down. With `API_URL=http://host:port` set it only runs the checks against that URL. The smoke test is not part of CI.

---

## Layout

```
app/
  main.py                   app, request middleware, CORS, /metrics, /health, error handlers
  core/
    config.py               settings, per-file grocery path resolution
    errors.py               ServiceUnavailableError (rendered as 503)
    logging_config.py       structlog setup and stdlib bridge
    metrics.py              custom Prometheus counters
  api/
    dates.py                shared start/end date check
    routes/                 one module per router: anomalies, dashboard, department_metrics,
                            dim_stores, insights, metrics, series, store_metrics
  db/session.py             lazy engine, get_db and get_optional_db dependencies
  models/economic.py        ORM models for raw.* and public_analytics.* (read-only)
  schemas/                  Pydantic response models: economic, grocery, insights
  services/
    economic.py             macro queries
    grocery.py              file loading and caching, filters, pagination, dashboard, /health probe
    insights.py             detection-quality report and verdict
  fixtures/                 bundled copies of the ETL canonical files
scripts/
  check_etl_contract.py     compare the pinned ETL constants with an ETL checkout
  inspect_schema.py         print the schemas and macro table columns of the configured database
  generate_smoke_sql.py     writes smoke_init.sql from the models
  smoke_init.sql            empty tables for the smoke stack (generated)
  smoke_test_container.sh   container smoke test
tests/                      pytest suite; contracts/etl_contract.json holds the pinned ETL constants,
                            integration/ needs PostgreSQL
mypy.ini                    type-check settings
docs/scale_and_performance.md
```

## How this was built

I built this project with AI coding assistance. I set the direction, made the design decisions and am responsible for the result.

## Related repositories

- [`Knot-shore-grocery-simulation-engine`](https://github.com/Caseykelly87/Knot-shore-grocery-simulation-engine) generates the daily store data the ETL ingests.
- [`economic-data-etl`](https://github.com/Caseykelly87/economic-data-etl) produces the canonical files this API serves and loads the macro tables.
- [`knot-shore-portal`](https://github.com/Caseykelly87/knot-shore-portal) is the Next.js portal that calls this API.
