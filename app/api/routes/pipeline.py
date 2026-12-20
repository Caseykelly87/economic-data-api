from fastapi import APIRouter, Query

from app.api.responses import NOT_SERVING
from app.schemas.pipeline import PipelineHealthOut
from app.services import pipeline_health as svc

router = APIRouter(tags=["health"])


@router.get("/health/pipeline", response_model=PipelineHealthOut, responses=NOT_SERVING)
def get_pipeline_health(
    runs: int = Query(
        default=svc.DEFAULT_RUNS,
        ge=1,
        le=svc.MAX_RUNS,
        description="How many of the newest pipeline runs to list.",
    ),
):
    """The pipeline's state for a status page, read from what the pipeline
    already writes: the newest rows of ops.pipeline_runs (newest first,
    with the dates each run loaded and the rows it wrote) and counts over
    the whole run log; how far the data reaches against the date it
    should reach; each dbt mart the summaries read (readable, current,
    last date, and its last build from marts.mart_builds); the row count
    of every landing table and mart the API reads; and the newest
    recorded dbt builds with the tests of the newest that warned, failed
    or errored (null before the ETL records builds). When the files are
    served there is no run log: the lists are empty and ``reason`` says
    why. The default request is cached for a minute per data state. 503
    with Retry-After while the database is busy."""
    return svc.pipeline_health(runs)
