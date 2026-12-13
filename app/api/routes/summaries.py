from datetime import date

from fastapi import APIRouter, HTTPException, Path, Query

from app.api.dates import check_date_range
from app.api.responses import NOT_SERVING
from app.api.routes.anomalies import SeverityLiteral
from app.schemas.summaries import (
    DashboardOut,
    DepartmentDetailOut,
    DepartmentsOut,
    ExceptionsOut,
    FreshnessOut,
    StoreDetailOut,
    StoresOut,
)
from app.services import summaries as svc

router = APIRouter(tags=["summaries"])


@router.get("/freshness", response_model=FreshnessOut)
def get_freshness():
    """Where the grocery data comes from, the latest date it covers, the
    latest pipeline run, and whether the data is stale."""
    return svc.get_freshness()


@router.get("/summary/dashboard", response_model=DashboardOut, responses=NOT_SERVING)
def get_dashboard():
    """Everything the dashboard page shows, over the whole loaded window:
    totals, the daily trend, the top five stores, flag counts, KPIs for
    the recent, prior and year-earlier periods, and trade-area totals."""
    return svc.get_dashboard()


@router.get("/summary/stores", response_model=StoresOut, responses=NOT_SERVING)
def get_stores():
    """One entry per store: sales, transactions and flag counts over the
    whole loaded window."""
    return svc.get_stores()


@router.get("/summary/stores/{store_id}", response_model=StoreDetailOut, responses=NOT_SERVING)
def get_store(store_id: int = Path(ge=1)):
    """One store's latest calendar year: totals, the daily trend against
    the year before, the department mix (exact duplicate rows dropped)
    and every flag for the store. 404 when the store is unknown."""
    try:
        return svc.get_store(store_id)
    except svc.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/summary/departments", response_model=DepartmentsOut, responses=NOT_SERVING)
def get_departments():
    """One entry per department over the whole loaded window, after
    dropping exact duplicate rows. Gross margin is weighted by net sales."""
    return svc.get_departments()


@router.get(
    "/summary/departments/{department_id}",
    response_model=DepartmentDetailOut,
    responses=NOT_SERVING,
)
def get_department(department_id: int = Path(ge=1)):
    """One department: totals, KPIs for the recent, prior and year-earlier
    periods, sales by store and the daily trend, after dropping exact
    duplicate rows. 404 when the department has no rows."""
    try:
        return svc.get_department(department_id)
    except svc.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/summary/exceptions", response_model=ExceptionsOut, responses=NOT_SERVING)
def get_exceptions(
    start_date: date | None = Query(
        default=None, description="Flags on or after this date (YYYY-MM-DD)"
    ),
    end_date: date | None = Query(
        default=None, description="Flags on or before this date (YYYY-MM-DD)"
    ),
    severity: SeverityLiteral | None = Query(
        default=None,
        description="Only flags of this severity: info, warning or critical",
    ),
    rule_id: str | None = Query(
        default=None,
        description="Only flags of this rule (a value from rule_ids); an unknown "
        "rule returns an empty page",
    ),
    store_id: int | None = Query(
        default=None,
        description="Only flags of this store; an unknown store returns an empty page",
    ),
    limit: int = Query(
        default=svc.EXCEPTIONS_ROW_CAP,
        ge=1,
        le=svc.EXCEPTIONS_ROW_CAP,
        description="Number of flags to return (1-1000)",
    ),
    offset: int = Query(
        default=0, ge=0, le=100_000, description="Number of flags to skip, newest first"
    ),
):
    """Flags in the range, newest first, with store names, counts by
    severity and the rule and store values for filter controls. Returns
    ``limit`` flags (default and maximum 1000) after skipping ``offset``,
    narrowed by ``severity``, ``rule_id`` and ``store_id`` when given.
    ``items``, ``total``, ``returned`` and ``truncated`` follow those
    filters; ``severity_counts``, ``rule_ids``, ``store_ids`` and
    ``store_days`` describe every flag in the date range, so filter
    controls keep all their options."""
    check_date_range(start_date, end_date)
    return svc.get_exceptions(
        start_date, end_date, limit, offset, severity=severity, rule_id=rule_id, store_id=store_id
    )
