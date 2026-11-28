from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.economic import SummaryOut
from app.schemas.insights import DetectionQualityOut
from app.services import economic as economic_svc
from app.services import insights as insights_svc

router = APIRouter(prefix="/insights", tags=["insights"])


@router.get("/summary", response_model=SummaryOut)
def get_summary(db: Session = Depends(get_db)):
    return economic_svc.get_summary(db)


@router.get("/detection-quality", response_model=DetectionQualityOut)
def get_detection_quality():
    """How well the ETL's detection rules found the anomalies the
    simulation injected. Recall and false-positive rate cover the three
    scored department rules only; the other rules have no injected
    anomalies to score against and are reported as unlabelled flag
    counts. ``contract`` is a pass/fail regression floor for the scored
    rules, not overall detection accuracy."""
    return insights_svc.get_detection_quality()
