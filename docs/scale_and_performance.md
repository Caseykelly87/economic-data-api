# Scale and Performance Decisions

## Purpose

This document records the deliberate small-data engineering choices in the
API service layer: why each is the right call at the current data volume,
the row count or condition where it would stop being the right call, and
what the replacement would be at that point. It exists so a reader can tell
the difference between code that is simple because the problem is small and
code that is simple because nobody thought about scale.

The honest caveat up front: I have not run this service under
production-scale load. The ceilings below are reasoned from how each pattern
grows with input size, not measured against a benchmark. Where I give a row
count, it is an order-of-magnitude judgment about where the pattern would
start to hurt, not a tested threshold.

## The data, in numbers

The bundled dataset (the knot-shore chain's frozen window), measured from
the fixtures (`python -c "import pandas as pd; print(len(pd.read_parquet('app/fixtures/department_daily_metrics.parquet')))"`
and the same for the other files):

| Source                     | Rows   | Grain                                  |
|----------------------------|--------|----------------------------------------|
| `store_daily_metrics`      | 16,081  | 24 stores open by 2025-12-31, each from its opening date (2024-01 to 2025-12) |
| `department_daily_metrics` | 160,665 | store, department and day              |
| `anomaly_flags`            | 1,289   | one row per flagged store-day-rule     |
| `dim_stores`               | 34      | one row per store of the chain, open or not |

The macro side reads economic time series from Postgres; those fact tables
are in the low thousands of rows. Every working set here fits in memory many
times over. That fact is the premise behind each decision below.

## Decision 1: Synchronous request handlers

**Decision.** The route layer uses synchronous `def` handlers, not
`async def`. The `async def` functions in the app (the request middleware's
`dispatch` and the two exception handlers) are async only because Starlette
requires those hooks to be coroutines; no route handler is.

**Why it is right at this scale.** The handlers sit on top of a synchronous
database driver and synchronous parquet reads. FastAPI runs a `def` handler
in a threadpool, so a blocking call inside it does not block the event loop , 
other requests keep being served while one handler waits on disk or the DB.
Writing `async def` over a blocking driver would be actively worse: the
blocking call would then run on the event loop thread and stall every other
in-flight request. Sync handlers over a sync data layer is the correct
pairing, not a shortcut.

**The ceiling.** This holds as long as the data layer is synchronous. If the
service moved to an async database driver (for example `asyncpg`) and an
async object store for the parquet reads, the handlers would migrate to
`async def` so they could `await` those calls directly and drop the
threadpool hop. The trigger is the data layer becoming async, not a row
count.

## Decision 2: In-memory pandas

**Decision.** In file mode the grocery side loads each parquet file into a
pandas DataFrame and does its filtering, grouping, and aggregation in pandas.
(Database mode is Decision 4.)

**Why it is right at this scale.** Thousands to tens of thousands of rows is
squarely in pandas' comfort zone. The largest frame is the 160,665-row
department table (about 1.7 MB as parquet); the whole working set fits in
memory with room to spare. A query engine or a distributed
framework would add operational surface and a dependency footprint to solve
a problem this dataset does not have.

**The ceiling.** The constraint is single-machine memory. When a working set
grows past what fits comfortably in RAM, tens of gigabytes and up, the move
is a columnar query engine that reads only the columns and row groups a query
needs (DuckDB over the parquet files is the natural first step, since it
keeps the single-process model), and only past that, distributed processing.
None of that is warranted here, and adding it now would be complexity without
a problem to point it at.

## Decision 3: Shared cached frames, read through a file-signature key

**Decision.** Each parquet file is read once into a DataFrame and kept in a
one-entry `lru_cache` keyed on the file's path, modification time and size.
Requests share the cached frame. When the ETL rewrites a file, the key
changes, the next request reads the new file, and the old frame is evicted.
The file repository filters with boolean indexing and sorts into new frames,
so it never changes the shared frame.

**Why it is right at this scale.** Reading a parquet file on every request
would cost more than the request itself; caching it costs one frame of memory
per file. Keying on modification time and size, rather than on the path
alone, means a nightly ETL run is picked up without a restart. An in-place
operation on a cached frame would corrupt it for every later request, so
the repository has none; there is no defensive copy, because at 160,665 rows
it would cost more than the filter.

**The ceiling.** A rewrite that keeps the same size within one filesystem
timestamp tick would not be noticed; for a nightly batch writer that is not a
realistic case, and an atomic rename by the ETL would rule it out. With more
than one worker process, each worker holds its own cached copy, so memory
grows with `WORKERS`.

## Decision 4: Push the work into Postgres, cache the summaries per run

**Decision.** In database mode every read is one SQL statement over the
landing tables: filters in `WHERE`, `ORDER BY` with `line_no` as the last
key, `LIMIT` and `OFFSET`, and `GROUP BY` for the aggregates, with exact
duplicate department rows removed by `SELECT DISTINCT` in a subquery. The
page summaries read the ETL's dbt serving marts, one statement each, and
fall back to that SQL over the landing tables while a mart is missing or
behind the latest load. They are cached in the process, keyed on the latest
pipeline run.
That key (the latest loaded date and the latest run) is read with one
statement per request, so a cache hit costs a single round trip. /health
follows the same rule: the data state, one statement for everything the
grocery half reports (each landing table's last date, the run history and
chain, every mart's last date and currency) and one for the macro half's
last refresh, three in all where it used to make fourteen.

**Why it is right at this scale.** The database grows by one day per run,
about 220 department rows a day (160,665 over the
731 days of the bundled data), more as the chain opens stores, and a Cloud Run instance with 512 MiB should
not load the whole history to answer one page. The indexes on `(date)` and
`(store_id, date)` cover the filters. The summaries change only when a run
writes data, so the run id is an exact cache key for mart and file answers,
which are never stale. Landing answers, served while a mart is behind the
latest load, also expire after 60 seconds (`LANDING_TTL_SECONDS`), so a mart
whose build has finished is served within a minute. The file path and the SQL path return the same
payloads, which the parity tests check.

**The ceiling.** Offset pagination reads and discards the skipped rows, so a
deep page costs more than a shallow one; at millions of rows keyset
pagination on `(date, store_id, ..., line_no)` would replace it. The
landing fallback scans the window it summarises; the marts carry the
summaries so that only the short gap between a load and its dbt build pays
for that. The serving marts are rebuilt in full on every build, which is
cheap at two years of data and grows with history. Each instance has its
own cache, which is fine at a maximum of one instance.

## Related

The ETL repo carries the same kind of annotation on its upsert path
(`economic-data-etl`, `src/load.py`), where the cost that scales is the
full-table read it does to diff against incoming rows. The fix named there , 
a database-side `INSERT ... ON CONFLICT ... DO UPDATE`, is the load-side analogue
of the ceilings above: keep the simple version while the data is small, and
know exactly what replaces it when it isn't.
