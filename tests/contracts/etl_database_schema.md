Copied verbatim from sections 1 and 2 of economic-data-etl's database schema document.
Replace it when the ETL publishes a change; tests/test_grocery_read_models.py parses it.

## 1. Tables created by `alembic upgrade head`

Revision `0001` (macro, unchanged from what `src/load.py` and `src/marts.py` already create; `IF NOT EXISTS`, so an existing macro database is adopted with its rows):

| Table | Columns (in order) |
|---|---|
| `raw.fact_economic_observations` | `series_id text not null`, `series_name text not null`, `date text not null` (ISO `YYYY-MM-DD`), `value double precision`, `source text not null`; PK `(series_id, date)` |
| `raw.dim_series` | `series_id text` PK, `series_name text not null`, `source text not null` |
| `staging.stg_economic_observations` | `series_id text not null`, `series_name text not null`, `observation_date date not null`, `value double precision`, `source text not null`; PK `(series_id, observation_date)` |
| `public_analytics.mart_inflation`, `mart_labor_market`, `mart_gdp` | `series_id text not null`, `observation_date date not null`, `series_name text not null`, `value double precision`, `source text`; PK `(series_id, observation_date)` |
| `public_analytics.mart_economic_summary` | `series_id text` PK, `series_name text not null`, `source text`, `latest_date date`, `latest_value double precision` |

Revision `0002` (grocery and ops):

| Table | Columns (in order) | Keys and indexes |
|---|---|---|
| `ops.pipeline_runs` | `run_id bigserial`, `started_at timestamptz not null`, `finished_at timestamptz`, `status text not null` (`running`, `succeeded`, `failed`; CHECK), `business_date_from date`, `business_date_to date`, `rows_store integer`, `rows_department integer`, `rows_flags integer`, `macro_status text` (`succeeded`, `failed`, `skipped`, or null; CHECK), `detail text` | PK `run_id` |
| `grocery.store_daily_metrics` | `date date not null`, `store_id integer not null`, `total_sales double precision not null`, `transaction_count integer not null`, `avg_basket_size double precision`, `labor_cost_pct double precision`, `load_id bigint not null`, `line_no integer not null` | no PK; index `(date)`, `(store_id, date)`; `load_id` FK to `ops.pipeline_runs` |
| `grocery.department_daily_metrics` | `date date not null`, `store_id integer not null`, `department_id integer not null`, `net_sales double precision not null`, `transactions integer not null`, `units_sold integer not null`, `gross_margin_pct double precision not null`, `load_id bigint not null`, `line_no integer not null` | same |
| `grocery.anomaly_flags` | `date date not null`, `store_id integer not null`, `rule_id text not null`, `actual_value double precision not null`, `expected_low double precision not null`, `expected_high double precision not null`, `distance_from_band double precision not null`, `severity_score double precision not null`, `severity_level text not null`, `load_id bigint not null`, `line_no integer not null` | same |
| `grocery.dim_stores` | `store_id integer`, `store_name text`, `address text`, `city text`, `zip text` (5 chars, zero padded, CHECK), `county_fips text` (5 chars, CHECK), `trade_area_profile text`, `sqft integer`, `open_date date`, `base_daily_revenue double precision` | PK `store_id`; upserted on every load |
| `grocery.promotions` | `department_id integer not null`, `start_date date not null`, `end_date date not null` (inclusive, CHECK end >= start), `load_id bigint not null` | FK `load_id`; extra landing table: the input `gross_margin_band` needs (chain-wide schedule from the sim's `promotions/promotions.csv`); replaced whole on each sim-tree load |

Semantics:
- `line_no` is the 0-based position of the row within its date in the order the batch transform emits rows. `ORDER BY date, line_no` over 2024-01-01..2025-12-31 reproduces the canonical parquet row order exactly (store: date, store_id; department: date, store_id, department_id, exact duplicates in file order; flags: date, store_id, rule_id).
- Loading a business date deletes that date's rows from the three daily tables and inserts the new ones in the same transaction. A multi-date load (backfill, load-canonical) is one transaction; `run-daily` commits one transaction per date.
- `load_id` = `ops.pipeline_runs.run_id` of the run that wrote the row.
- "Data through" = `max(date)` in `grocery.store_daily_metrics`. "Last run" = the row with the highest `run_id` in `ops.pipeline_runs`.
- `ops.pipeline_runs` lifecycle: a command holds a session advisory lock for its whole run, so at most one row is `running` with a live owner. Any exit (error, Ctrl-C, cancelled job) closes the row as `failed` with the dates already committed; a row left `running` by a killed process is closed by the next command as `failed`, `detail = 'abandoned'`. A second command while one runs exits 1 (log event `run_in_progress`) and writes no row. `detail` holds no driver text for database errors (class and SQLSTATE only) and is capped at 500 characters.
- NaN in the parquet (`avg_basket_size` on a zero-transaction day, `labor_cost_pct` on a zero-sales day) is stored as NULL.

## 2. Objects built by dbt (`warehouse/`, Postgres target)

Schemas: `grocery_staging` (views, plus the seed `detection_rule_groups`) and `marts` (tables). Sources are the `grocery.*` landing tables. Staging drops `load_id`/`line_no`; `grocery_staging.stg_department_daily_metrics` keeps one copy of each exact duplicate department row (identical in all seven landed values) with `source_row_count`.

`marts.department_summary`: one row per `(period_grain, period_month, department_id)`.

| Column | Type | Meaning |
|---|---|---|
| `period_grain` | text | `window` (whole loaded department window, one row per department) or `month` (calendar month) |
| `period_month` | date | first day of the calendar month; null on `window` rows |
| `period_start`, `period_end` | date | first and last date this department has a row in the period |
| `department_id` | integer | |
| `net_sales` | double precision | sum over rows after dropping exact duplicates |
| `transactions`, `units_sold` | bigint | same rows |
| `store_count` | integer | distinct stores with a row |
| `days_with_sales` | integer | distinct dates with a row (for `avg_daily_sales = net_sales / days_with_sales`) |
| `gross_margin_dollars` | double precision | `sum(net_sales * gross_margin_pct)` |
| `gross_margin_pct` | double precision | sales-weighted: `gross_margin_dollars / net_sales` (null when net_sales is 0) |
| `revenue_share` | double precision | `net_sales / sum(net_sales of all departments in the same period)` |
| `exact_duplicate_rows_dropped` | integer | rows removed for this department and period |

`marts.store_daily_sales`: one row per store-day.

| Column | Type |
|---|---|
| `date` | date |
| `store_id` | integer |
| `store_name`, `trade_area_profile` | text |
| `total_sales` | double precision |
| `transaction_count` | integer |
| `avg_basket_size`, `labor_cost_pct` | double precision (nullable) |
| `flag_count`, `info_count`, `warning_count`, `critical_count` | integer (0 when no flags) |

Values are unrounded doubles; the API rounds (money 2 dp, ratios 6 dp) as its contract says. In `department_summary` net sales are summed as `numeric(14,2)` cents and then cast to double, so they are exact to the cent; other sums in SQL can differ from pandas in the last bits, so compare after rounding. On the frozen window (checked): department 1 window row net_sales 51,214,572.31, gross_margin_pct 0.453733 (rounded), transactions 1,502,545, units 4,807,680, store_count 8; window rows sum to 456,705,055.34 with 29 exact duplicate rows dropped; 240 month rows; `store_daily_sales` 5,848 rows and 476 flags. The marts exist only after `dbt build`; the API must keep its SQL fallback over the landing tables.

Also in `marts`: `dim_store`, `dim_fiscal_date`, `fct_store_daily_sales`, `fct_department_margin_by_fiscal_period`, `fct_anomaly_summary`. The DuckDB target over the canonical files is retired (models were not portable with differences confined to the sources); `dbt build` needs a migrated and loaded Postgres.
