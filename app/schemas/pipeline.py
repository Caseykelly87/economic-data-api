"""Response model for /health/pipeline: the pipeline's run history, how
fresh the data is, each serving mart's last build and the row count of
every table the API reads.

Everything here is read from what the ETL and its dbt project already
write (ops.pipeline_runs, marts.mart_builds, the landing tables and the
marts). dbt's test results are not among them, so this answer has none.
"""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PipelineRun(_Strict):
    run_id: int
    status: str = Field(description="running, succeeded or failed.")
    macro_status: str | None = Field(
        description="succeeded, failed or skipped for the macro refresh; null when the run "
        "did not record one."
    )
    trigger: str | None = Field(
        description="What started the run (cloud-scheduler, github-schedule, manual or "
        "compose-rehearsal). Null for runs started without one and while the ETL's database "
        "lacks the column."
    )
    chain_id: str | None = Field(
        description="The chain the run loaded. Null for runs without one and while the ETL's "
        "database lacks the column."
    )
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None = Field(
        description="Seconds from start to finish; null while the run has not finished."
    )
    business_date_from: date | None = Field(
        description="First date the run loaded; null when it loaded no new date."
    )
    business_date_to: date | None = Field(
        description="Last date the run loaded; null when it loaded no new date."
    )
    rows_store: int | None
    rows_department: int | None
    rows_flags: int | None


class RunTotals(_Strict):
    runs: int = Field(description="Rows in ops.pipeline_runs.")
    succeeded: int
    failed: int
    running: int
    first_started_at: datetime | None = Field(description="When the oldest recorded run started.")
    last_succeeded_at: datetime | None = Field(
        description="When the newest successful run finished."
    )
    failed_since_last_success: int = Field(
        description="Failed runs newer than the newest successful run."
    )


class MartBuild(_Strict):
    name: str
    readable: bool = Field(description="The API's role can read the mart.")
    current: bool = Field(
        description="The mart covers the latest load, so the summaries read it (the same rule "
        "as /health)."
    )
    data_through: date | None = Field(description="Last date in the mart; null for dim_store.")
    source_load_id: int | None = Field(
        description="The landing load (run id) the mart's last build read, from "
        "marts.mart_builds; null when the mart has no row there."
    )
    built_at: datetime | None = Field(
        description="When dbt last built the mart, from marts.mart_builds; null when the mart "
        "has no row there. A build row is written as the model builds, before its tests run, "
        "so it does not say the tests passed."
    )


class TableRows(_Strict):
    table: str = Field(description="schema.table")
    layer: Literal["landing", "mart"]
    rows: int | None = Field(description="count(*); null when the table cannot be read.")


class PipelineHealthOut(_Strict):
    source: Literal["database", "fixture"] = Field(
        description="'database' when the run log and tables below were read; 'fixture' when "
        "the API serves its bundled files, which have no run log (the lists are then empty)."
    )
    reason: Literal["not_configured", "unreachable", "error", "empty"] | None = Field(
        description="Why the bundled files are served; null in database mode."
    )
    as_of: datetime
    data_through: date | None = Field(description="Latest date in the store daily metrics.")
    target_data_through: date = Field(
        description="The date the data should reach now: yesterday in America/Chicago once "
        "09:00 there has passed, the day before yesterday until then."
    )
    on_target: bool | None = Field(
        description="Whether data_through has reached target_data_through. Null when the files "
        "are served."
    )
    stale: bool = Field(description="As on /freshness.")
    chain_id: str | None = Field(
        description="The chain the database holds: the chain of its latest successful run that "
        "names one."
    )
    runs: list[PipelineRun] = Field(
        description="The newest rows of ops.pipeline_runs, newest first; as many as the runs "
        "parameter asks for. Empty when the files are served or the run log cannot be read."
    )
    run_totals: RunTotals | None = Field(
        description="Counts over the whole run log; null when the files are served or the run "
        "log cannot be read."
    )
    marts: list[MartBuild] | None = Field(
        description="Each dbt mart the summaries read; null when the files are served."
    )
    tables: list[TableRows] | None = Field(
        description="Row counts of the landing tables and marts the API reads; null when the "
        "files are served."
    )
