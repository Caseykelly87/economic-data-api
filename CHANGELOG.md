# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.0] - 2026-11-29

### Added
- Integration tests that run the macro service and routes against a real PostgreSQL database
  (`tests/integration/`). They cover series listing with stable pagination, observations with
  date filters, the summary endpoint, an empty database and the macro component of `/health`.
  They are skipped unless `TEST_DATABASE_URL` is set and names a database that ends in `_test`
  or starts with `test_`.
- `mypy` type checking over `app` and `scripts`, configured in `mypy.ini`.
- A PostgreSQL service container, the `mypy` step and path filters in the CI workflow, so a
  change that only touches documentation does not run the suite.
- `CHANGELOG.md`, `CONTRIBUTING.md` and a pull request template.
- `/insights/detection-quality` serves the report's optional `holdout` block, the same scoring
  on a second simulation seed the thresholds were not fitted on, and `scope.window` and
  `scope.training_seed`. All are `null` when the report does not have them. The holdout tests
  against fitting to the specific injected instances; it does not test other anomaly types,
  rates or magnitude ranges, and the docs and field descriptions say so. The `contract`
  verdict does not use it.

### Changed
- The bundled `detection_quality.json` is the ETL's report with the holdout block, and its
  SHA-256 pin is updated. The four parquet files are unchanged.
- The test client library is `httpx2`, the one Starlette 1.10 recommends for its `TestClient`.
  The suite now runs without the deprecation warning.
- Type annotations in the logging setup and the dashboard summary so the type checker passes
  without changing behaviour.

## [1.0.0] - 2026-11-29

### Added
- Grocery endpoints served from the ETL's canonical files: `/store-metrics`,
  `/department-metrics`, `/anomalies`, `/dashboard-summary`, `/dim-stores` and
  `/insights/detection-quality`. Each file resolves to its live path when that file exists and to
  the bundled copy in `app/fixtures/` otherwise.
- Macro endpoints read from PostgreSQL: `/series`, `/series/{series_id}`, `/metrics/inflation`,
  `/metrics/unemployment`, `/metrics/gdp` and `/insights/summary`. They answer 503 with the
  missing variable names when no database is configured.
- `/health` with separate grocery and macro components, `/metrics` in Prometheus format, structured
  logging and an `X-Request-ID` header on every response.
- A pinned contract with the ETL: bundled fixtures checked by SHA-256, and the rule ids, severity
  levels and detection thresholds checked against `tests/contracts/etl_contract.json`.
- CI that runs `ruff`, the test suite with a 90 percent coverage gate and `pip-audit`.

### Changed
- The detection-quality report scopes recall and the false-positive rate to the scored rules and
  reports the other rules as flag counts, with a pass/fail verdict marked as a regression floor.
- Dependencies are pinned to releases with no known advisories.
