# API Testing Notes

How this repository's test suite is organized and what counts as a good test here. For engineers extending the suite, and for the portal, which consumes the HTTP responses these tests pin.

The pipeline runs sim engine -> ETL -> this API -> portal. The test vocabulary below is shared with the sim engine's and ETL's `__TESTING_NOTES.md`.

## Running

```bash
ruff check app scripts tests
python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90
```

These are the two checks CI runs on Python 3.12. `python -m pytest --collect-only -q` prints the current test count. The suite needs no database, no network and no environment variables.

## Conventions

- Plain pytest functions and classes, no custom framework.
- `tests/conftest.py` provides `client`: a FastAPI `TestClient` with both database dependencies (`get_db` and `get_optional_db`) overridden by a `MagicMock` session, and `mock_db`, that session.
- Route tests patch the service with `unittest.mock.patch`; settings are changed with `patch.object` or `monkeypatch.setattr` on the shared `settings` object.
- Tests that change grocery paths clear the read caches with `svc._clear_grocery_caches()` (an autouse fixture in the grocery and contract modules).
- A test that needs the 500 path builds its own `TestClient(app, raise_server_exceptions=False)` so it sees the response a real client would get.

## Grading tests

- **Business-correctness:** asserts a specific value computable from the inputs independently of the code: a served number read off the canonical parquet, a total recomputed from the source, a status code for a stated condition.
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
- Department rows that are not unique: `test_department_duplicates.py` pins that the 29 injected exact duplicate rows are served as they are, that summing a duplicated store-day overstates the store total while dropping exact duplicates recovers it, that detection flags those days, and that paging through a store returns every row once despite ties on the sort key. The cross-grain reconciliation test uses a store-day without duplicates.
- Identifier coercion: `test_etl_contract.py::test_api_dim_stores_enforces_string_identifier_schema` runs the int-to-string `zip` and `county_fips` coercion against the real parquet.

**Macro read path**

- `test_economic_service.py` runs `app/services/economic.py` against an in-memory SQLite database with `raw` and `public_analytics` attached as schemas and a few seeded rows. It covers inclusive date bounds, skipped unparseable observation dates, the latest observation per series, the `series_id` filter, and `/series` pages that neither overlap nor skip a series. The seed rows are inserted out of `series_id` order, so a query without `ORDER BY` fails the ordering tests.
- `test_database_optional.py` covers a deployment with no database settings: the app starts, grocery endpoints serve data, macro endpoints return 503 with the missing variable names, `/health` reports `not_configured` and stays `healthy`, and the engine sets a connect timeout.

**Detection quality**

- `test_insights.py` serves the scored and unscored rule blocks and `scope` as the ETL wrote them, pins values read off the bundled report, and checks that the verdict says it covers only the scored rules (`covers`, `rule_ids`, `description`, reasons prefixed `scored rules:`). A report whose `scope` claims the rates cover other rules is rejected with a 500 rather than served with that wording.
- The same file pins the `holdout` block (seed 43, 313 of 313 store-days) and the report `window` and `training_seed`, and checks both report shapes: with a `holdout` it is served and the verdict ignores it, without one `holdout`, `scope.window` and `scope.training_seed` are `null` and the report is still served. A holdout that does not fit the model is rejected with a 500.

**Health**

- `test_health.py`: overall status and HTTP code for each combination of grocery and macro state; per-file `source` and overall `mode` (`live`, `fixture`, `mixed`) including a live path that is set but missing; a truncated copy of each of the five files making the probe fail; and no filesystem paths in the payload.

**Cross-cutting**

- Input validation: `422` for malformed parameters in each route module, `400` for an inverted date range on every ranged endpoint (`test_date_ranges.py`), `404` for an unknown series.
- Errors and correlation: `test_request_correlation.py` checks request-id validation and that a route raising an unhandled exception still returns the fixed 500 body with the request id, the CORS header and a `request_handled` log line. `test_resilience.py` checks the 500 body does not leak the exception text.
- Logging: `test_observability.py` checks level filtering, JSON fields, the stdlib `extra=` bridge, and the `logger` field on stdlib lines.

## Upstream contracts

Two files pin what the API takes from `economic-data-etl`.

**`test_etl_contract.py`: the bundled data.** The five files in `app/fixtures/` are copies of the ETL's `data/processed/canonical/`. `test_bundled_fixture_matches_canonical_sha256` compares each file's SHA-256 with a value captured on the ETL side and pinned in `EXPECTED_FIXTURE_SHA256`; JSON is hashed after converting CRLF to LF, so the result is the same on Windows and Linux. The other tests assert values read off those files: a known store-day, the cross-grain reconciliation, the `dim_stores` coercion, Store 1's 2025 revenue (also quoted on the portal's architecture page), and that serving the same files from live paths gives identical responses for every grocery endpoint, with `/health` reporting `live`. A hash proves the copy is identical, not that the data is right; the value tests cover the second part.

**`test_etl_constants_contract.py`: copied constants.** The accepted `rule_id` and `severity_level` values, the response field lists, and the detection thresholds are copies of ETL constants. `tests/contracts/etl_contract.json` records each one with its ETL file and the ETL commit it was taken from. The tests fail if the API's copies drift from that file, and need no ETL checkout. `scripts/check_etl_contract.py <etl checkout>` compares the file with the ETL side; the test module also runs it against small fake ETL trees to check that it passes on a match and names the constant on a mismatch.

When the ETL regenerates its canonical files, copy them into `app/fixtures/`, update `EXPECTED_FIXTURE_SHA256`, and expect the value tests to need their pinned numbers updated. When the ETL changes a constant, update `etl_contract.json` and the API code together.

## Known gaps

- Route modules for the grocery and macro endpoints are mostly structural, because the service is mocked; served values are covered by the service, contract and SQLite tests instead.
- `test_metrics.py` has paired `*_returns_200` and `*_returns_list` tests that overlap.
- The concurrency test in `test_resilience.py` passes whether or not the services copy the cached frame first, because boolean indexing already builds new frames. It guards against a future in-place operation, not the current code.
- The macro tests use SQLite, not Postgres. Postgres-only behaviour (for example row order without `ORDER BY`) is reasoned about, not executed.
- The container smoke test (`scripts/smoke_test_container.sh`) is not run in CI.
