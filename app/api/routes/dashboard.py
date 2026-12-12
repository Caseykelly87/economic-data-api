from datetime import date

import structlog
from fastapi import APIRouter, Query

from app.api.dates import check_date_range
from app.api.responses import NOT_SERVING
from app.schemas.grocery import DashboardSummaryOut
from app.services import grocery as svc

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/dashboard-summary", tags=["dashboard"])


@router.get("", response_model=DashboardSummaryOut, responses=NOT_SERVING)
def get_dashboard_summary(
    start_date: date = Query(..., description="Start of the summary window (YYYY-MM-DD)"),
    end_date: date = Query(..., description="End of the summary window (YYYY-MM-DD)"),
):
    """Composed KPI overview for the portal dashboard: totals,
    top-store rankings, exception counts by severity, and a daily
    sales trend across the supplied date range."""
    check_date_range(start_date, end_date)
    return svc.get_dashboard_summary(start_date=start_date, end_date=end_date)
