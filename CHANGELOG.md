# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Signed-in exception triage under `/triage`, off unless `TRIAGE_ENABLED` is true: who the user
  is and their workspace, the exception list with each flag's triage state, one flag with its
  notes and audit trail, acknowledge, a status change that refuses a stale version (409 with the
  state now), notes, the orphaned triage rows and a one-click demo sandbox. Clerk session tokens
  are checked as RS256 against `CLERK_JWT_KEY` or the issuer's JWKS, with issuer, expiry and
  authorized party checks (`app/core/auth.py`); the routes use a second small pool as `ks_app`
  (`TRIAGE_DATABASE_URL`) and name the user for each transaction, so the ETL's row-level
  security decides every read and write (`app/db/triage_session.py`). Database refusals map to
  403, 404, 409, 422, 429 and 503 with a stable `code`. Setting the status a flag already has
  changes nothing. `GET /triage/demo/capacity` says, with no token, whether a demo can start, so
  the portal asks before it creates a sign-in account. The triage pool refuses to serve (503)
  while its role could step around row-level security; every triage answer carries
  `Cache-Control: no-store`; after a failed JWKS read the routes answer 503 at once for 30
  seconds. The deploy workflow mounts the `TRIAGE_DATABASE_URL` secret. Adds `PyJWT[crypto]`.
  `openapi.json` gains the triage paths.
- `dbt_builds` and `dbt_problems` on `/health/pipeline`: the newest 10 dbt builds from the ETL's
  `ops.dbt_builds` (status, the load each built from, test and model counts) and the tests of the
  newest build that did not pass, from `ops.dbt_test_results`. Both are `null` in file mode and on
  a database the ETL has not yet migrated to revision 0007. `openapi.json` gains `DbtBuild` and
  `DbtProblem`.
- `/health/pipeline` (`runs`, 1 to 100, default 30): the newest pipeline runs with the dates
  each loaded and the rows it wrote, counts over the whole run log, freshness against the target
  date, each serving mart's last build from `marts.mart_builds`, and the row count of every
  landing table and mart the API reads. Read only; cached for 60 seconds per data token; empty
  lists in file mode. `openapi.json` gains `PipelineHealthOut` and its parts. It reports no dbt
  test results, because none are stored where the API reads.
- `served_from` (`landing` or `fixture`) and `data_through` on `/store-metrics`,
  `/department-metrics`, `/anomalies` and `/dashboard-summary`; top-level `data_through` on every
  `/summary/*` page; headers `X-Served-From` and `X-Data-Through` on `/dim-stores`.
- A 503 body with `detail`, `reason` and `data_through`, declared on every grocery route in
  `openapi.json`.
- `severity`, `rule_id` and `store_id` on `/summary/exceptions`. `items`, `total`, `returned` and
  `truncated` follow the filters; `severity_counts`, `rule_ids`, `store_ids` and `store_days` still
  describe the whole date range. An unknown `severity` is 422; an unknown `rule_id` or `store_id`
  gives an empty page. The marts, the landing tables and the files answer alike.
- Chain-aware store fields: `/dim-stores` and the `store` object of `/summary/stores/{id}`
  carry `street` (no house number), `subdivision`, `region`, `close_date` and `is_open`;
  `/summary/stores` entries carry `street`, `subdivision`, `city`, `zip`, `region`,
  `open_date`, `close_date` and `is_open`. Location fields are nullable (a chain without
  places has none).
- `store_days` (store rows, the denominator of a flag rate) on the dashboard totals and periods
  and on `/summary/exceptions` (store rows from `window.start` to `window.end`).
- `grocery_pipeline.chain_id` on `/health` (the chain of the latest successful run that names
  one) and `chain_id` on each recent run; `null` before the ETL's `chain_id` column exists.
- `scripts/check_etl_contract.py` compares the bundled fixtures' detection rules with the
  chain's rules file;
  `--contract` checks another copy of the contract.
- `tests/integration/test_earlier_schema.py`: the API against the schema it deploys onto
  (before the ETL's revision 0005 and its first build of `marts.mart_builds`).
- `grocery_pipeline.recent_runs` on `/health`: the last 7 rows of `ops.pipeline_runs`, newest
  first (run id, status, macro status, trigger, start and finish times, duration, row counts),
  read in one statement. `trigger` is `null` for runs started without one and while the ETL's
  `trigger` column does not exist; a missing or unreadable run log gives an empty list.
- `grocery_pipeline.on_target` and `grocery_pipeline.target_data_through` on `/health`: the data
  should reach yesterday in America/Chicago once 09:00 there has passed (`ON_TARGET_CUTOFF_LOCAL`),
  the day before yesterday until then. `on_target` is `null` when the files are served. The
  three fields are additive and change no status; `openapi.json` gains `RecentRun` and the new
  properties.
- The `/summary/*` endpoints read the ETL's dbt serving marts in database mode, one statement
  per request, and fall back to the landing tables when a mart is missing, unreadable, of an
  older shape or behind the latest load (each mart's `source_load_id` against the newest
  `load_id` of the landing store table). Landing answers are cached for 60 seconds.
- `served_from` (`mart`, `landing` or `fixture`) on every summary response, and
  `grocery_pipeline.served_from` and `grocery_pipeline.marts` (readable, current, last date per
  mart) on `/health`.
- Named models for the `/health` payload in the OpenAPI document, and a committed `openapi.json`
  written by `scripts/export_openapi.py`; a test fails when it differs from the app.
- `scripts/export_summary_snapshots.py`: every summary the portal requests, without `freshness`
  and `served_from`, in deterministic files with a SHA-256 manifest; `--check` and `--base-url`.
- `scripts/capture_mart_fixtures.py` and `tests/fixtures/marts/`: the ETL's marts for the frozen
  window, loaded by the PostgreSQL tests, which compare mart, landing and file answers for every
  summary request the portal makes.
- `scripts/check_etl_contract.py` also compares the pinned mart columns with the ETL's dbt
  contracts.
- `limit` (1 to 1000, default 1000) and `offset` (0 to 100000, default 0) on
  `/summary/exceptions`. `total` and the counts still cover every flag in the range, and
  `truncated` is true while flags remain after the page. A call without parameters returns
  the same payload as before.
- `macro_pipeline.last_refresh` on `/health`: status, run id and finish time of the latest
  pipeline run whose `macro_status` is set and not `skipped`, or `null`. It changes no status.

### Changed
- The Deploy workflow deploys a tested commit only when it changed `app/`, the `Dockerfile`, a
  requirements file, `openapi.json` or `deploy.yml` itself (`scripts/deploy_paths.py`). Before, a
  merge that changed only a workflow, a test or a script built a new image and rolled out a new
  revision with the same app code. A run started by hand always deploys.
- The deploy turns on Cloud Run's startup CPU boost (`--cpu-boost`): 2 vCPU while an instance
  starts and for 10 s after, so the one instance should be ready sooner after an idle spell and
  Cloud Run should answer fewer waiting requests with its own 500.
- The suite measures coverage with sys.monitoring (`.coveragerc`), loads its test data with
  `COPY` and computes the snapshot tests' summaries once: 952 s to 159 s for the full run with
  coverage on the same machine.
- `docs/deploy.md` describes `DATABASE_URL_SECRET_VERSION`, the Secret Manager version of
  `DATABASE_URL` each deploy pins (`latest` until it is set).
- The dashboard and department period comparisons (`pop`, `yoy`) are described in the OpenAPI
  document as whole-chain figures that include stores opened between the periods.
- Trade areas are ordered by the ETL's profiles data instead of a list in code: the landing
  fallback follows the dashboard mart's order, and file mode reads `trade_area_profiles.csv`
  (bundled with the fixtures). A new profile needs no code change.
- The summaries judge each mart by its row in `marts.mart_builds`, in the same statement that
  reads the mart; a database without that table is judged by the per-row `source_load_id` of
  the earlier release.
- Stores count only while they trade, as the ETL's marts count them: a store not open by the
  last date of the data is not in `/dim-stores` or `/summary/stores` and its page is a 404; a
  trade area is listed only for a profile with data, its `store_count` is its stores open on
  the last day and its `avg_sales_per_store` shares each day's sales among the stores that
  traded that day; a department's `total_stores` counts the stores that traded. With the same
  stores every day each figure equals the earlier one.
- `address` on the store dimension holds the street (no house number), for clients written
  before `street`; on a database not yet migrated it is the earlier street line.
- The bundled fixtures are the knot-shore chain (the chain the live site serves): 24 stores
  open by 2025-12-31 and 10 opening later, 16,081 store-days, 1,289 flags. Fixture-mode figures
  change accordingly; the test marts are captured from the ETL's build of the same window.
- `/health` reads the database in three statements (the data state, the grocery half, the macro
  half) instead of fourteen; the macro half's last-refresh query also shows the database
  answers.
- The `/health` trigger examples name the values the platform records: `cloud-scheduler`,
  `github-schedule`, `manual` and `compose-rehearsal`.
- `requirements-dev.txt` includes `requirements.txt`.
- Summary figures are computed from exact decimals and rounded half away from zero, as the
  marts do, in the landing fallback and from the files. An exact half cent (common in an average
  over two stores) used to round either way depending on the float sum. No figure on the frozen
  window changes.
- The pinned schema document lists the marts the API reads with their contract columns;
  `marts.department_summary` has period, store and day rows instead of month rows.
- The departments summary no longer reads the mart inside the repository; the repository answers
  from the landing tables only.
- The boot log reports `grocery_data_source` at info with `mode="database"` when `DATABASE_URL` is usable; the fixture warning is kept for a service that will serve the bundled files, and an unusable `DATABASE_URL` is named in it without repeating the value.
- The one-time invalid `DATABASE_URL` warning flag is checked and set under the module lock.
- CI no longer skips the suite for every `*.md` file: the root prose files and `docs/` are listed by name, so a change to `tests/contracts/etl_database_schema.md` runs the tests that read it.
- The dashboard store-cap test runs the real service instead of a list sliced in the test.
- The grocery data state (latest date and latest pipeline run) is read in one SQL statement
  per request instead of three; a database with a missing table still takes the separate
  checks.
- Route tests that only returned a mocked response and checked that it came back are removed;
  the routes are covered by the service, contract and parity tests.
- The Tests workflow starts on every pull request. A `changes` job lists the changed files with
  `git diff`, the suite runs unless all of them are documentation or repository templates, and a
  `gate` job always runs and fails when a job it waits on failed or was cancelled. `gate` is the
  one check to require on `main`. Before, a pull request that changed only documentation started
  no workflow, so a required check never reported. Pushes to `main` run as before, so the Deploy
  workflow is unchanged.

### Fixed
- `/store-metrics`, `/department-metrics` and `/anomalies` in database mode count and page in one
  REPEATABLE READ snapshot. Before, a load that committed between the two statements could make
  `total` differ from the rows the pages hold.
- The grocery file cache does not keep a frame that was read while its file was being replaced.
  Before, it was cached under the old file's time and size and could be served again if a file
  with that time and size came back.
- The unhandled-error log (`unhandled_exception`) carries the exception type, its message with
  URLs, credentials, connection settings, addresses, absolute paths and host names masked, and the
  stack frames as `stack`. It no longer logs the raw message or a rendered traceback, which ends
  with that message.
- `/health` while the database is busy answers its documented body (503, `Retry-After: 5`,
  `grocery_pipeline.reason` `busy`, `served_from` and `marts` null) instead of the bare busy
  error, and does not query the busy database a second time for the macro half. `reason` gains
  `busy` and `served_from` becomes nullable in `openapi.json`.
- With `DATABASE_URL` set and the database not serving (unreachable, an error, no rows), grocery
  requests past the bundled files' last date answered 200 with zero totals. They now answer 503
  with the reason, the files' last date and `Retry-After`; requests the files cover are answered
  from them with `served_from: fixture`.
- `stale` in `/freshness`, `/health` and every summary is true while a configured database is not
  serving.
- A server that refuses connections while starting up or when it has no slot free is busy (503,
  `Retry-After: 5`), not down; it no longer sends the API to the files for 30 seconds.
- The summary cache is sized from the store and department counts (pages plus 8, at least 32);
  a full pass over the 38 pages of the 24-store chain no longer evicts itself.
- The deploy moves traffic to a new revision only after its `/health` answers 200 with
  `mode: database` (`served_from` `mart` or `landing`).
- CI runs with a read-only token, pins actions to commits and fails on any dependency advisory
  not listed in `.github/audit-allowlist.txt`.
- The README no longer lists `http_requests_inprogress`, which `/metrics` does not expose.

## [1.2.0] - 2026-12-02

### Added
- Database mode for the grocery endpoints. With `DATABASE_URL` set and rows in
  `grocery.store_daily_metrics`, filters, ordering and pagination run in SQL over the ETL's
  landing tables; otherwise the bundled files are served as before. Ties are ordered by
  `line_no`, so both sources return identical pages on the same data. A database that is
  unreachable, empty or missing its tables falls back to the files, says why, and is retried
  after `DB_RETRY_AFTER_SECONDS`.
- Read models for the grocery landing tables, `ops.pipeline_runs` and
  `marts.department_summary`, checked against a pinned copy of the ETL's schema document.
- Page summary endpoints: `/summary/dashboard`, `/summary/stores`, `/summary/stores/{id}`,
  `/summary/departments`, `/summary/departments/{id}` and `/summary/exceptions`, each with a
  freshness block, and `/freshness` on its own. Margins are weighted by net sales and department
  figures drop exact duplicate rows first and report how many. The departments index uses the
  dbt mart when it is present and current.
- An in-process cache for the summaries, keyed on the latest pipeline run or on the files'
  identity.
- `DATABASE_URL`, accepted as `postgresql://`, `postgres://` or `postgresql+psycopg2://`, and
  pool settings for a pooled serverless database (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`,
  `DB_POOL_RECYCLE_SECONDS`).
- PostgreSQL tests that load the bundled files into the landing tables and compare every row
  and summary endpoint across both sources.
- A Cloud Run deploy workflow that does nothing until `GCP_PROJECT_ID` is set, and
  `docs/deploy.md` with the variables and the secret it expects.
- `scripts/generate_smoke_sql.py`, which writes `scripts/smoke_init.sql` from the models.
- `DB_POOL_TIMEOUT`. A busy database (no free pooled connection in time, or a statement
  cancelled by `statement_timeout`) answers 503 with `Retry-After: 5` and leaves database mode on;
  only a failed connection switches to the bundled files.

### Changed
- `/health` reports per data set `source`, `readable` and `data_through`, plus `reason`,
  `last_run` and `stale`; `files` is now `datasets`.
- `store_id` and `department_id` accept any positive integer; unknown ids return an empty page
  instead of 422.
- Database errors on the macro endpoints answer 503 instead of 500, and no log line carries a
  database error message, a host or a file path.
- `/insights/detection-quality` adds to `grocery_data_source_total`.
- The image installs wheels only, listens on `$PORT`, logs JSON and checks its health with
  Python instead of curl. `DB_CONNECT_TIMEOUT` defaults to 5 seconds.
- The testing notes describe the checks CI runs and the database tests.
- Average labor cost is the pandas mean of the store-day values in (date, store_id) order in both
  sources, so database and file mode round it the same way on every range.
- A department mart the API cannot read is skipped for that summary only.
- A `DATABASE_URL` that cannot be parsed counts as not configured instead of failing every request.
- Only the unfiltered `/summary/exceptions` set is cached, and the cache holds at most 32 entries.
- Pipeline run times are returned in UTC whatever the database session's time zone.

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
