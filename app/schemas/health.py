"""The /health payload, as named models for the OpenAPI document.

/health builds its answer as plain data and returns it with the status
code (200 or 503) the component states give, so these models document
the shape rather than produce it. tests/test_health.py and
tests/integration/test_health_database.py validate real answers against
them (unknown keys are rejected), so the document cannot drift from
what the endpoint returns.
"""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.summaries import LastRunOut, ServedFrom


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatasetHealth(_Strict):
    source: Literal["database", "live", "fixture"]
    readable: bool
    data_through: date | None = Field(description="Latest date the data set covers.")


class MartHealth(_Strict):
    readable: bool = Field(description="The API's role can read the mart.")
    current: bool = Field(
        description="The mart covers the latest load, so the summaries it serves are read "
        "from it. False while a build is pending or when it cannot be read."
    )
    data_through: date | None = Field(description="Last date in the mart; null for dim_store.")


class RecentRun(_Strict):
    run_id: int
    status: str
    macro_status: str | None
    trigger: str | None = Field(
        description="What started the run, as the platform records it: cloud-scheduler, "
        "github-schedule, manual or compose-rehearsal. Null for runs started without one and "
        "while the ETL's database lacks the column."
    )
    chain_id: str | None = Field(
        description="The chain the run loaded (reference-8, knot-shore, ...). Null for runs "
        "without one and while the ETL's database lacks the column."
    )
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None = Field(
        description="Seconds from start to finish; null while the run has not finished."
    )
    rows_store: int | None
    rows_department: int | None
    rows_flags: int | None


class GroceryHealth(_Strict):
    status: Literal["healthy", "unavailable"]
    mode: Literal["database", "live", "fixture", "mixed"]
    reason: Literal["not_configured", "unreachable", "error", "empty", "busy"] | None = Field(
        description="Why the database is not serving, or null when it is or none is "
        "configured. 'busy': the database is there but did not answer in time; the response "
        "is 503 with Retry-After and nothing was read."
    )
    data_through: date | None
    last_run: LastRunOut | None
    stale: bool = Field(
        description="True when the data cannot be current: the database's data is more than "
        "2 days behind today in America/Chicago, or a database is configured but not serving "
        "(reason says why). False for files with no database configured."
    )
    datasets: dict[str, DatasetHealth]
    chain_id: str | None = Field(
        description="The chain the database holds: the chain of its latest successful run "
        "that names one. Null when the files are served, and before any run names a chain."
    )
    served_from: ServedFrom | None = Field(
        description="What the summaries are served from: 'mart' (every mart current), "
        "'landing' (at least one summary falls back to the landing tables) or 'fixture' (the "
        "bundled files). Null while the database is busy, because nothing was read."
    )
    marts: dict[str, MartHealth] | None = Field(
        description="Each dbt mart the summaries read; null when the files are served."
    )
    recent_runs: list[RecentRun] = Field(
        description="The last seven rows of ops.pipeline_runs, newest first; empty when the "
        "files are served or the run log cannot be read."
    )
    on_target: bool | None = Field(
        description="Whether data_through has reached target_data_through. Null when the files "
        "are served."
    )
    target_data_through: date = Field(
        description="The date the data should reach now: yesterday in America/Chicago once "
        "09:00 there has passed, the day before yesterday until then."
    )


class MacroRefresh(_Strict):
    status: str
    run_id: int
    finished_at: datetime | None


class MacroHealth(_Strict):
    status: Literal["healthy", "unavailable", "not_configured"]
    reason: str | None = None
    last_refresh: MacroRefresh | None


class HealthOut(_Strict):
    status: Literal["healthy", "degraded", "unhealthy"]
    version: str
    grocery_pipeline: GroceryHealth
    macro_pipeline: MacroHealth
