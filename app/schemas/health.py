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

from app.schemas.summaries import SERVED_FROM, LastRunOut, ServedFrom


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


class GroceryHealth(_Strict):
    status: Literal["healthy", "unavailable"]
    mode: Literal["database", "live", "fixture", "mixed"]
    reason: Literal["not_configured", "unreachable", "error", "empty"] | None
    data_through: date | None
    last_run: LastRunOut | None
    stale: bool
    datasets: dict[str, DatasetHealth]
    served_from: ServedFrom = SERVED_FROM
    marts: dict[str, MartHealth] | None = Field(
        description="Each dbt mart the summaries read; null when the files are served."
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
