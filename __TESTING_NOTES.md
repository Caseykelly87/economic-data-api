# API Testing Notes

How this repository's test suite is organized and what counts as a good test here. For engineers extending the suite, and for the portal, which consumes the HTTP responses these tests pin.

The pipeline runs sim engine -> ETL -> this API -> portal. The test vocabulary below is shared with the sim engine's [testing notes](https://github.com/Caseykelly87/Knot-shore-grocery-simulation-engine/blob/main/docs/testing.md) and the ETL's [`__TESTING_NOTES.md`](https://github.com/Caseykelly87/economic-data-etl/blob/main/__TESTING_NOTES.md).

## Running

```bash
ruff check app scripts tests
mypy
python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90
```

These are the checks CI runs on Python 3.12, followed by `pip-audit`. `python -m pytest --collect-only -q` prints the current test count.

The tests in `tests/integration/` need PostgreSQL. They run when `TEST_DATABASE_URL` names a database whose name ends in `_test` or starts with `test_`, for example `postgresql+psycopg2://postgres:postgres@localhost:5432/economic_test`, and are skipped otherwise. CI runs them against a `postgres:16` service container, so a CI run executes the whole suite; a local run without the variable needs no database, no network and no environment variables. The coverage gate holds both ways.

## Conventions

- Plain pytest functions and classes, no custom framework.
- `tests/conftest.py` provides `client`: a FastAPI `TestClient` with both database dependencies (`get_db` and `get_optional_db`) overridden by a `MagicMock` session, and `mock_db`, that session.
- Route tests patch the service with `unittest.mock.patch`; settings are changed with `patch.object` or `monkeypatch.setattr` on the shared `settings` object.
- Tests that change grocery paths clear the read caches with `svc._clear_grocery_caches()` (an autouse fixture in the grocery and contract modules). Tests of the page summaries clear the response cache with `response_cache.clear()`.
- `tests/integration/conftest.py` adds `grocery_engine` (the landing tables filled from the bundled files once per session by `tests/integration/grocery_db.py`), `use_database` (points `DATABASE_URL` at it for one test) and `restore_canonical` (reloads the files after a test that changes the tables).
- A test that needs the 500 path builds its own `TestClient(app, raise_server_exceptions=False)` so it sees the response a real client would get.

## Grading tests

- **Business-correctness:** asserts a specific value computable from the inputs independently of the code: a served number read off the bundled parquet, a total recomputed from the source, a status code for a stated condition.
- **Structural:** asserts shape only (status, keys, types), or that a route forwarded a parameter to the service. Fine for routing; not enough for logic that computes or selects data.
- **Ceremony:** runs code and verifies nothing that the setup does not already guarantee. Not kept.

Two techniques recur in the business-correctness tests:

- **Independently derived expectations.** `test_dashboard_summary_required_fields` asserts `total_sales == round(df["total_sales"].sum(), 2)`, recomputed from the parquet, rather than a snapshot of the response.
- **Cross-grain invariants.** `test_api_cross_grain_reconciliation` sums the department `net_sales` rows for one store-day and asserts they equal that store-day's `total_sales`, read through a different endpoint and file.

## What each area is tested by

**Grocery read path**

- Loading, schema and dtypes: `test_grocery_service.py` (row counts, `datetime.date` values in `date`, a known store-day value). A missing file raises `ServiceUnavailableError` and the route answers 503 without naming the path.
- Cache freshness: `test_live_file_rewritten_in_place_is_served_without_restart` and `test_same_size_rewrite_is_detected_by_mtime` rewrite a live file between two calls and assert the second call serves the new contents. `test_unchanged_live_file_is_read_once` asserts an unchanged file is read once. The same rule for `detection_quality.json` is in `test_insights.py`.
- Filtering and pagination: `test_grocery_service.py` asserts the filtered totals and the exact rows on each page under the service's sort order. `test_resilience.py` hits the page and offset caps concurrently.
- Department rows that are not unique: `test_department_duplicates.py` pins that the injected exact duplicate rows are served as they are, that summing a duplicated store-day overstates the store total while dropping exact duplicates recovers it, that detection flags those days, and that paging through a store returns every row once despite ties on the sort key. The cross-grain reconciliation test uses a store-day without duplicates.
- Identifier coercion: `test_etl_contract.py::test_api_dim_stores_enforces_string_identifier_schema` runs the int-to-string `zip` and `county_fips` coercion against the real parquet.

**Database mode and parity**

- `tests/integration/test_grocery_loader.py` proves the test loader follows the database contract: `ORDER BY date, line_no` gives back each file's rows in the file's order.
- `tests/integration/test_grocery_parity.py` calls every row endpoint and `/dashboard-summary` across a spread of filters and pages in database mode and in fixture mode and asserts identical payloads; it also walks every `/store-metrics` page and compares whole tables row by row through both repositories, duplicates included.
- `tests/integration/test_summary_parity.py` loads the ETL's marts for the frozen window (`tests/fixtures/marts/`) next to the landing tables and asserts that every summary request the portal makes (every store and department, ids read from the data) and the exceptions parameters give the same figures from the mart, from the landing tables and from the files, and that each says which answered (`served_from`). It then produces the fallback states for real: each mart dropped, the previous `department_summary` shape, a new day before the build, an old date loaded again after it, a build that rebuilt some marts and stopped before `dashboard_summary` and `store_summary` (the review's reproduction: those two answer from landing with the new figures, the rebuilt ones from the mart), marts built before `source_load_id` existed, marts the role cannot read. It also checks that a summary reads its mart with one statement, that mart answers are cached until the next run, that landing answers are cached for `LANDING_TTL_SECONDS` (with a fake clock), that a newer load is seen at once and a mart that becomes current within the TTL, and that a run that finishes makes the next request recompute.
- `tests/test_exact_rounding.py` states the rounding rule on a real half-cent case: 49,720,573.33 and 33,803,870.12 average to 41,762,221.725, which the float sum puts just below the tie; the trade-area and department averages must give .73, as the marts do.
- `tests/integration/test_mart_parity_live.py` is opt-in (`ETL_MARTS_DATABASE_URL`): against a database the ETL loaded and built, it compares mart and landing answers for every portal request, for windows the captured marts do not cover, and on the frozen window the files too (`ETL_FILES_DIR` for a chain other than the bundled one, such as the ETL's reference-8 canonical files).
- `tests/integration/test_earlier_schema.py` runs the API against the schema it deploys onto: grocery tables before the ETL's revision 0005 (`address`, no `street`, no `chain_id`), no `marts.mart_builds`, and marts of the earlier release. Every summary is answered from the database, the department and exception marts by the per-row currency rule, and `/health` stays healthy.
- `test_store_openings.py`, `tests/integration/test_store_openings_database.py` and `test_chain_counts.py` state the counting rules for a chain whose stores open over time: a store not open by the last date is not listed and has no page, `is_open` marks a closed store, and trade areas, `total_stores` and `store_days` count stores only on the days they trade (a hand-checkable three-store chain).
- `tests/integration/test_grocery_database_states.py` covers empty and missing landing tables (fixtures, reason `empty`), no run yet, a missing run log, that the data state is read in one SQL statement, data after 2025, replace-per-date, and a database failure part way through a request (answered from the files).
- `test_grocery_source.py` covers the cases without a database: no URL, a refused connection, the wait before the next try. `test_no_secrets_in_logs.py` calls every endpoint against a refusing database and asserts that neither the host nor the password appears in a response or a log event.
- `test_database_busy.py` and `tests/integration/test_slow_database.py` separate a busy database from a missing one: a role with a short `statement_timeout` held up by a table lock, and an exhausted one-connection pool, both answer 503 with `Retry-After` and leave database mode on. `test_malformed_database_url.py` covers a `DATABASE_URL` that cannot be parsed. `test_summary_parity.py` also covers marts the role cannot read, and `test_health_database.py` how `/health` reports them.
- `test_labor_mean.py` checks average labor cost on every day, every month and the whole window against the formula the file-only API used, and the parity test checks both sources on the same ranges.
- `test_grocery_read_models.py` parses the pinned copy of the ETL's schema document (`tests/contracts/etl_database_schema.md`) and compares it with the read models.

**Page summaries**

- `test_summaries.py` recomputes each summary figure from the parquet files with pandas: whole-window totals, period KPIs, top stores, trade areas, the store year against the year before, department shares after dropping exact duplicates, margins weighted by net sales (and that they differ from the simple mean), exceptions newest first, paged with `limit` and `offset` (pages join up to the whole set, counts and filter values cover every flag, `truncated` while flags remain, 422 outside the ranges) and a parameterless call equal to the first 1000-row page. `test_summary_parity.py` runs the paged and date-filtered exceptions requests in both modes. `test_periods.py` states the comparison-period rule case by case, and the stale rule is tested against the America/Chicago date with a fixed clock.

**Macro read path**

- `test_economic_service.py` runs `app/services/economic.py` against an in-memory SQLite database with `raw` and `public_analytics` attached as schemas and a few seeded rows. It covers inclusive date bounds, skipped unparseable observation dates, the latest observation per series, the `series_id` filter, and `/series` pages that neither overlap nor skip a series. The seed rows are inserted out of `series_id` order, so a query without `ORDER BY` fails the ordering tests.
- `tests/integration/test_macro_service_postgres.py` and `test_macro_routes_postgres.py` run the same service and routes against PostgreSQL, with no dependency override.
- `test_database_optional.py` covers a deployment with no database settings: the app starts, grocery endpoints serve data, macro endpoints return 503 with the missing variable names, `/health` reports `not_configured` and stays `healthy`, and the engine sets a connect timeout.

**Detection quality**

- `test_insights.py` serves the scored and unscored rule blocks and `scope` as the ETL wrote them, pins values read off the bundled report, and checks that the verdict says it covers only the scored rules (`covers`, `rule_ids`, `description`, reasons prefixed `scored rules:`). A report whose `scope` claims the rates cover other rules is rejected with a 500 rather than served with that wording.
- The same file pins the `holdout` block (seed 43, 818 of 820 store-days) and the report `window` and `training_seed`, and checks both report shapes: with a `holdout` it is served and the verdict ignores it, without one `holdout`, `scope.window` and `scope.training_seed` are `null` and the report is still served. A holdout that does not fit the model is rejected with a 500.

**Health**

- `test_health.py`: overall status and HTTP code for each combination of grocery and macro state; per data set `source`, `readable` and `data_through`, overall `mode` (`live`, `fixture`, `mixed`) including a live path that is set but missing; a truncated copy of each of the five files making the probe fail; an unreachable database reported as `reason: unreachable`; and no filesystem paths in the payload. `tests/integration/test_health_database.py` covers database mode, the stale flag, the absence of connection details, and `macro_pipeline.last_refresh` (the latest run whose `macro_status` is not `skipped`, `null` without a run log); a run log that cannot be read leaves the macro status alone (`test_health.py`).
- `tests/integration/test_health_database.py` also pins that a call reads the database in three statements over three connection checkouts (the data state, the grocery half, the macro half), names the chain of the latest successful run that names one, and falls back without the trigger and chain columns.

**Cross-cutting**

- Input validation: `422` for malformed parameters in each route module, `400` for an inverted date range on every ranged endpoint (`test_date_ranges.py`), `404` for an unknown series.
- Errors and correlation: `test_request_correlation.py` checks request-id validation and that a route raising an unhandled exception still returns the fixed 500 body with the request id, the CORS header and a `request_handled` log line. `test_resilience.py` checks the 500 body does not leak the exception text.
- Logging: `test_observability.py` checks level filtering, JSON fields, the stdlib `extra=` bridge, and the `logger` field on stdlib lines.

## Upstream contracts

Two files pin what the API takes from `economic-data-etl`.

**`test_etl_contract.py`: the bundled data.** The five files in `app/fixtures/` are the knot-shore chain's frozen window as the ETL's `scripts/build_canonical_fixtures.py` writes it (the command is next to the hashes). `test_bundled_fixture_matches_canonical_sha256` compares each file's SHA-256 with a value captured on the ETL side and pinned in `EXPECTED_FIXTURE_SHA256`; JSON is hashed after converting CRLF to LF, so the result is the same on Windows and Linux. The other tests assert values read off those files: a known store-day, the cross-grain reconciliation, the `dim_stores` coercion, Store 1's 2025 revenue (also quoted on the portal's architecture page), and that serving the same files from live paths gives identical responses for every grocery endpoint, with `/health` reporting `live`. A hash proves the copy is identical, not that the data is right; the value tests cover the second part.

**`test_etl_constants_contract.py`: copied constants.** The accepted `rule_id` and `severity_level` values, the response field lists, and the detection thresholds are copies of ETL constants. `tests/contracts/etl_contract.json` records each one with its ETL file and the ETL commit it was taken from. The tests fail if the API's copies drift from that file, and need no ETL checkout. `scripts/check_etl_contract.py <etl checkout>` compares the file with the ETL side; the test module also runs it against small fake ETL trees to check that it passes on a match and names the constant on a mismatch.

When the ETL's build of those files changes (`scripts/check_etl_contract.py` reports it when the chain's detection rules change), copy them into `app/fixtures/`, update `EXPECTED_FIXTURE_SHA256`, and expect the value tests to need their pinned numbers updated. When the ETL changes a constant, update `etl_contract.json` and the API code together.

## Known gaps

- The route test modules (`test_store_metrics.py`, `test_anomalies.py`, `test_department_metrics.py`, `test_dashboard.py`, `test_series.py`, `test_metrics.py`) mock the service and check only validation and argument forwarding. Served values come from the service, contract and parity tests; the macro routes are run for real only in the PostgreSQL tests.
- The concurrency test in `test_resilience.py` passes whether or not the services copy the cached frame first, because boolean indexing already builds new frames. It guards against a future in-place operation, not the current code.
- The integration tests build the landing tables from the API's read models, not from the ETL's migrations, and load the marts from a captured copy of the ETL's build (`scripts/capture_mart_fixtures.py`), not from dbt. The read-model test and `scripts/check_etl_contract.py` keep the columns in step with the ETL's schema document and dbt contracts; a change to a mart's SQL that keeps its columns is caught only after the captured copy is refreshed, or by the live parity test against a real build.
- The container smoke test (`scripts/smoke_test_container.sh`) is not run in CI.
