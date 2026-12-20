The grocery database as economic-data-etl defines it. Section 1 follows the ETL's
`docs/database.md` and migrations (revisions `0001` to `0005`); section 2 lists the marts this API reads, with the columns and types of
their enforced dbt contracts (`warehouse/models/marts/_summaries.yml` and `_marts.yml`).
Replace it when the ETL publishes a change. tests/test_grocery_read_models.py holds the API's
read models to it, and `python scripts/check_etl_contract.py <etl checkout>` holds section 2 to
the ETL's contracts.

## 1. Tables created by `alembic upgrade head`

Revision `0001` (macro, unchanged from what `src/load.py` and `src/marts.py` already create; `IF NOT EXISTS`, so an existing macro database is adopted with its rows):

| Table | Columns (in order) |
|---|---|
| `raw.fact_economic_observations` | `series_id text not null`, `series_name text not null`, `date text not null` (ISO `YYYY-MM-DD`), `value double precision`, `source text not null`; PK `(series_id, date)` |
| `raw.dim_series` | `series_id text` PK, `series_name text not null`, `source text not null` |
| `staging.stg_economic_observations` | `series_id text not null`, `series_name text not null`, `observation_date date not null`, `value double precision`, `source text not null`; PK `(series_id, observation_date)` |
| `public_analytics.mart_inflation`, `mart_labor_market`, `mart_gdp` | `series_id text not null`, `observation_date date not null`, `series_name text not null`, `value double precision`, `source text`; PK `(series_id, observation_date)` |
| `public_analytics.mart_economic_summary` | `series_id text` PK, `series_name text not null`, `source text`, `latest_date date`, `latest_value double precision` |

Revision `0002` (grocery and ops), with the columns later revisions add (`0004`: `ops.pipeline_runs.trigger`; `0005`: `grocery.dim_stores` `address` renamed to `street` and cleared, `subdivision`, `close_date`, `region` added; `ops.pipeline_runs.chain_id` added):

| Table | Columns (in order) | Keys and indexes |
|---|---|---|
| `ops.pipeline_runs` | `run_id bigserial`, `started_at timestamptz not null`, `finished_at timestamptz`, `status text not null` (`running`, `succeeded`, `failed`; CHECK), `business_date_from date`, `business_date_to date`, `rows_store integer`, `rows_department integer`, `rows_flags integer`, `macro_status text` (`succeeded`, `failed`, `skipped`, or null; CHECK), `detail text`, `trigger text` (what started the run: `cloud-scheduler`, `github-schedule`, `manual` or `compose-rehearsal`, or null; CHECK 1 to 32 of `[a-z0-9_-]`), `chain_id text` (the chain the run loaded, from the sim's `manifest.json`, `reference-8` for `load-canonical`, or null; CHECK `^[a-z0-9][a-z0-9-]{0,63}$`) | PK `run_id`; the database holds the chain of its latest successful run that names one |
| `grocery.store_daily_metrics` | `date date not null`, `store_id integer not null`, `total_sales double precision not null`, `transaction_count integer not null`, `avg_basket_size double precision`, `labor_cost_pct double precision`, `load_id bigint not null`, `line_no integer not null` | no PK; index `(date)`, `(store_id, date)`; `load_id` FK to `ops.pipeline_runs` |
| `grocery.department_daily_metrics` | `date date not null`, `store_id integer not null`, `department_id integer not null`, `net_sales double precision not null`, `transactions integer not null`, `units_sold integer not null`, `gross_margin_pct double precision not null`, `load_id bigint not null`, `line_no integer not null` | same, plus index `(department_id, date)` (revision `0003`) |
| `grocery.anomaly_flags` | `date date not null`, `store_id integer not null`, `rule_id text not null`, `actual_value double precision not null`, `expected_low double precision not null`, `expected_high double precision not null`, `distance_from_band double precision not null`, `severity_score double precision not null`, `severity_level text not null`, `load_id bigint not null`, `line_no integer not null` | same |
| `grocery.dim_stores` | `store_id integer`, `store_name text`, `street text` (street name, no house number), `city text`, `zip text` (5 chars, zero padded, CHECK), `county_fips text` (5 chars, CHECK), `trade_area_profile text`, `sqft integer`, `open_date date`, `base_daily_revenue double precision`, `subdivision text`, `close_date date` (first day without rows; CHECK after `open_date`), `region text` | PK `store_id`; upserted on every load; every store of the chain, including stores not open yet; `street`, `subdivision`, `city`, `zip`, `county_fips`, `region` are null for a chain without places |
| `ops.dbt_builds` | `build_id bigserial`, `invocation_id uuid not null`, `load_id bigint`, `started_at timestamptz not null`, `finished_at timestamptz not null`, `status text not null` (`succeeded`, `failed`; CHECK), `tests_pass`, `tests_warn`, `tests_fail`, `tests_error`, `tests_skipped`, `models_ok`, `models_error`, `models_skipped` (integer not null, CHECK not negative), `dbt_version text not null`, `recorded_at timestamptz not null` | PK `build_id`; UNIQUE `invocation_id`; `load_id` FK to `ops.pipeline_runs`; revision `0007`: one row per dbt build, written by the ETL's recorder (`python -m src.dbt_results record`) after the build |
| `ops.dbt_test_results` | `build_id bigint not null`, `test_id text not null`, `test_name text not null`, `model text`, `status text not null` (`pass`, `warn`, `fail`, `error`, `skipped`; CHECK), `failures integer`, `seconds double precision not null` | PK `(build_id, test_id)`; FK `build_id` ON DELETE CASCADE; revision `0007`; rows of builds older than 90 days are deleted by the recorder, the build rows are kept |
| `grocery.promotions` | `department_id integer not null`, `start_date date not null`, `end_date date not null` (inclusive, CHECK end >= start), `load_id bigint not null` | FK `load_id`; extra landing table: the input `gross_margin_band` needs (chain-wide schedule from the sim's `promotions/promotions.csv`); replaced whole on each sim-tree load |

Semantics:
- `line_no` is the 0-based position of the row within its date in the order the batch transform emits rows. `ORDER BY date, line_no` over 2024-01-01..2025-12-31 reproduces the canonical parquet row order exactly (store: date, store_id; department: date, store_id, department_id, exact duplicates in file order; flags: date, store_id, rule_id).
- Loading a business date deletes that date's rows from the three daily tables and inserts the new ones in the same transaction. A multi-date load (backfill, load-canonical) is one transaction; `run-daily` commits one transaction per date.
- `load_id` = `ops.pipeline_runs.run_id` of the run that wrote the row.
- "Data through" = `max(date)` in `grocery.store_daily_metrics`. "Last run" = the row with the highest `run_id` in `ops.pipeline_runs`.
- `ops.pipeline_runs` lifecycle: a command holds a session advisory lock for its whole run, so at most one row is `running` with a live owner. Any exit (error, Ctrl-C, cancelled job) closes the row as `failed` with the dates already committed; a row left `running` by a killed process is closed by the next command as `failed`, `detail = 'abandoned'`. A second command while one runs exits 1 (log event `run_in_progress`) and writes no row. `detail` holds no driver text for database errors (class and SQLSTATE only) and is capped at 500 characters.
- NaN in the parquet (`avg_basket_size` on a zero-transaction day, `labor_cost_pct` on a zero-sales day) is stored as NULL.


Created by the warehouse build (`on-run-start`, `create table if not exists`), not by a migration, and written by every build of a serving mart (a dbt post-hook upsert). The read role is granted `select` on it by every build:

| Table | Columns (in order) | Keys and indexes |
|---|---|---|
| `marts.mart_builds` | `mart_name text not null` (`dashboard_summary`, `store_summary`, `department_summary`, `exception_list`), `source_load_id bigint` (the landing load the mart reflects: `max(load_id)` of `grocery.store_daily_metrics` when its inputs were read, the lowest of its inputs' for a serving mart; null only when the landing tables were empty), `built_at timestamptz not null` | PK `mart_name` |

A mart is current exactly when its row's `source_load_id` is not distinct from `max(load_id)` of `grocery.store_daily_metrics`; no row (never built by a release that writes it) is not current unless the landing tables are empty.

## 2. Marts this API reads (built by dbt in `warehouse/`, schema `marts`)

dbt builds these after every load (`python run_dbt.py build`); each has an enforced contract, so the columns, their order and their types below are what the build creates. Each build of a serving mart (`dashboard_summary`, `store_summary`, `department_summary`, `exception_list`) writes its row in `marts.mart_builds` (section 1); a mart is current exactly when that row's `source_load_id` equals `max(load_id)` of `grocery.store_daily_metrics`, and the API answers from it only then. The three table marts also keep `source_load_id` on every row, always equal to their build row; a database built by an earlier release has no `marts.mart_builds`, and there the per-row value decides. Figures in the serving marts are final: money rounded to cents and ratios to 6 decimals, from exact decimals, half away from zero; department figures after dropping exact duplicate rows. The API maps columns to response fields and does no arithmetic on them. A mart may be missing (before the first build after a release adds it), unreadable (no grant) or of an earlier shape; the API then answers from the landing tables. Stores count only while they trade: a store that has not opened by the last date of the store data has no row in `store_summary`, is not in any trade area's `store_count`, and is not in `department_summary.total_stores`.

`marts.dashboard_summary`: serves `GET /summary/dashboard`; rows told apart by `section` (`window`, `period`, `day`, `store`, `trade_area`); rebuilt in full on every build.

| Column | Type | Meaning |
|---|---|---|
| `section` | text | window, period, day, store or trade_area. |
| `period` | text | recent, pop or yoy on period rows; null elsewhere. |
| `period_start` | date | First date of the window or period. |
| `period_end` | date | Last date of the window or period. |
| `date` | date | The day, on day rows. |
| `store_id` | integer | Store key, on store rows. |
| `store_name` | text | Store name, "Store <id>" when the store is missing from the dimension. |
| `trade_area_profile` | text | Profile, on trade_area rows. |
| `sort_order` | integer | Rank by sales on store rows; display order on trade_area rows. |
| `store_count` | integer | Stores of the trade area open on the window's last day (trade_area rows). |
| `total_sales` | double precision | Net sales, dollars, rounded to cents. |
| `total_transactions` | bigint | Transactions (window, period and day rows). |
| `avg_labor_cost_pct` | double precision | Mean of the store-day labor rates (not sales-weighted), 6 decimals; null when every value is missing. |
| `avg_sales_per_store` | double precision | Trade area sales per store: each day's sales divided by the trade area's stores open that day, summed over the window, rounded to cents. With the same stores open every day this is sales over the store count. |
| `exception_count` | integer | Flags in the window or period, or of the trade area's stores within the window. |
| `info_count` | integer | Window flags at info severity (window row). |
| `warning_count` | integer | Window flags at warning severity (window row). |
| `critical_count` | integer | Window flags at critical severity (window row). |
| `store_days` | bigint | Store rows in the window or period (window and period rows): the number of store-days traded, the denominator of a flag rate when stores open and close. |
| `source_load_id` | bigint | The landing load this mart reflects, on every row: the lowest of what its inputs were built from, each being max(load_id) of grocery.store_daily_metrics when that input read the landing tables. Every load writes store rows under a new, higher run id, so a value below the landing tables' current max(load_id) means this mart is behind them. |

`marts.store_summary`: serves `GET /summary/stores` (the `store` rows) and `GET /summary/stores/{store_id}` (every row of the store), for every store that has opened by the last date of the store data; rows told apart by `section` (`store`, `day`, `department`, `flag`); rebuilt in full on every build; empty with no store data.

| Column | Type | Meaning |
|---|---|---|
| `section` | text | store, day, department or flag. |
| `store_id` | integer | Store key, on every row. |
| `store_name` | text | Display name (store rows). |
| `street` | text | Street name, without a house number (store rows). |
| `subdivision` | text | Subdivision or neighbourhood (store rows). |
| `city` | text | City (store rows); empty for a chain without places. |
| `zip` | text | Five-digit ZIP code (store rows); empty for a chain without places. |
| `county_fips` | text | Five-digit county FIPS code (store rows); empty for a chain without places. |
| `region` | text | The chain's region for the store (store rows), or empty. |
| `trade_area_profile` | text | Trade area profile (store rows). |
| `sqft` | integer | Sales floor area (store rows). |
| `open_date` | date | First day the store trades (store rows). |
| `close_date` | date | First day the store no longer trades (store rows); empty while it trades. |
| `is_open` | boolean | The store trades on the last date of the store data (store rows): it has no close date or closes after that date. Stores that open after that date have no rows in this mart at all. |
| `base_daily_revenue` | double precision | The sim's baseline daily sales (store rows). |
| `window_start` | date | First date of the store data, all stores (store rows); null with no store data. |
| `window_end` | date | Last date of the store data, all stores (store rows). |
| `total_sales` | double precision | Whole-window sales, 0 when the store has none (store rows); the day's sales (day rows). Cents. |
| `total_transactions` | bigint | Whole-window transactions, 0 when none (store rows). |
| `exception_count` | integer | The store's flags over all dates (store rows). |
| `info_count` | integer | Of those, info (store rows). |
| `warning_count` | integer | Of those, warning (store rows). |
| `critical_count` | integer | Of those, critical (store rows). |
| `current_year` | integer | Calendar year of the store's last date; null when the store has no rows. |
| `prior_year` | integer | current_year - 1. |
| `year_start` | date | First date of the store's current-year rows. |
| `year_end` | date | Last date of the store's current-year rows. |
| `year_total_sales` | double precision | Current-year sales, cents; 0 with no rows. |
| `year_total_transactions` | bigint | Current-year transactions; 0 with no rows. |
| `year_avg_labor_cost_pct` | double precision | Mean of the current year's labor rates, 6 decimals; null when none. |
| `year_duplicate_rows_dropped` | integer | Exact duplicate department rows dropped in the store's current year. |
| `date` | date | The day (day rows) or the flag date (flag rows). |
| `prior_year_total_sales` | double precision | Sales on the same calendar day a year earlier (day rows); null on 29 February or when that day has no row. |
| `department_id` | integer | Department key (department rows). |
| `net_sales` | double precision | The department's current-year net sales, cents (department rows). |
| `revenue_share` | double precision | Department sales over the store's current-year department sales, 6 decimals; 0 when that total is 0. |
| `rule_id` | text | Rule (flag rows). |
| `actual_value` | double precision | As landed (flag rows). |
| `expected_low` | double precision | As landed (flag rows). |
| `expected_high` | double precision | As landed (flag rows). |
| `distance_from_band` | double precision | As landed (flag rows). |
| `severity_score` | double precision | As landed (flag rows). |
| `severity_level` | text | As landed (flag rows). |
| `source_load_id` | bigint | The landing load this mart reflects, on every row: the lowest of what its inputs were built from, each being max(load_id) of grocery.store_daily_metrics when that input read the landing tables. Every load writes store rows under a new, higher run id, so a value below the landing tables' current max(load_id) means this mart is behind them. |

`marts.department_summary`: serves `GET /summary/departments` (the `window` rows) and `GET /summary/departments/{department_id}` (every row of the department); rows told apart by `period_grain` (`window`, `period`, `store`, `day`); rebuilt in full on every build.

| Column | Type | Meaning |
|---|---|---|
| `period_grain` | text | window, period, store or day. |
| `period` | text | recent, pop or yoy on period rows; null elsewhere. |
| `period_start` | date | First date the department has a row (window rows), or the period's first day (period rows). |
| `period_end` | date | Last date the department has a row (window rows), or the period's last day (period rows). |
| `department_id` | integer | Department key, on every row. |
| `date` | date | The day (day rows). |
| `store_id` | integer | Store key (store rows). |
| `store_name` | text | Store name, "Store <id>" when missing from the dimension (store rows). |
| `trade_area_profile` | text | The store's profile, "unknown" when missing from the dimension (store rows). |
| `sort_order` | integer | Rank of the store within the department by sales (store rows). |
| `net_sales` | double precision | Net sales, cents; 0 for a period with no rows. |
| `transactions` | bigint | Transactions that included the department (window, period and store rows). |
| `units_sold` | bigint | Units sold (window rows). |
| `store_count` | integer | Stores with at least one row for the department (window rows). |
| `days_with_sales` | integer | Distinct dates with a row (window rows). |
| `gross_margin_dollars` | double precision | Sum of net_sales * gross_margin_pct, unrounded (window rows). |
| `gross_margin_pct` | double precision | gross_margin_dollars over net_sales, 6 decimals; null when net_sales is 0 (window rows). |
| `avg_daily_sales` | double precision | Net sales over dates with a row, cents; 0 for a period with no rows (window and period rows). |
| `revenue_share` | double precision | The department's sales over all departments' sales in the window or period, 6 decimals; 0 when that total is 0. |
| `exact_duplicate_rows_dropped` | integer | Landing rows dropped as exact duplicates for the department (window rows). |
| `data_start` | date | First date of any department row (window rows). |
| `data_end` | date | Last date of any department row (window rows). |
| `total_stores` | integer | Stores with department rows in the data window (window rows): stores that traded, so a store not yet open is not counted. |
| `source_load_id` | bigint | The landing load this mart reflects, on every row: the lowest of what its inputs were built from, each being max(load_id) of grocery.store_daily_metrics when that input read the landing tables. Every load writes store rows under a new, higher run id, so a value below the landing tables' current max(load_id) means this mart is behind them. |

`marts.exception_list`: serves `GET /summary/exceptions`; one row per flag, primary key `(date, store_id, rule_id)`; incremental by date; its currency is only in `marts.mart_builds`.

| Column | Type | Meaning |
|---|---|---|
| `date` | date | The flagged store-day's date. |
| `store_id` | integer | Store key. Not tied to dim_store, so a flag for a store missing from the dimension is still served (with no name). |
| `rule_id` | text | The rule that fired. |
| `actual_value` | double precision | The observed value, in the rule's unit. |
| `expected_low` | double precision | Lower edge of the expected range. |
| `expected_high` | double precision | Upper edge of the expected range. |
| `distance_from_band` | double precision | How far the value sits outside the range. |
| `severity_score` | double precision | Distance in band half-widths, or abs(z). |
| `severity_level` | text | info, warning or critical. |
| `load_id` | bigint | The pipeline run that wrote the landed flag. |

`marts.dim_store`: store names for `GET /summary/exceptions`; one row per store of the chain, open or not.

| Column | Type | Meaning |
|---|---|---|
| `store_id` | integer | Store key. |
| `store_name` | text | Display name. |
| `street` | text | Street name, without a house number. |
| `subdivision` | text | Subdivision or neighbourhood. |
| `city` | text | City; empty for a chain without places. |
| `zip_code` | text | Five-digit ZIP code, as text; empty for a chain without places. |
| `county_fips` | text | Five-digit county FIPS code, as text; empty for a chain without places. |
| `region` | text | The chain's region for the store, or empty. |
| `trade_area_profile` | text | One of the profiles in the trade_area_profiles seed. |
| `square_feet` | integer | Sales floor area. |
| `open_date` | date | First day the store trades. |
| `close_date` | date | First day the store no longer trades; empty while it trades. |
| `base_daily_revenue` | numeric(14, 2) | The sim's baseline daily net sales for the store, dollars. |