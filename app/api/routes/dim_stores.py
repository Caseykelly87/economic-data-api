import structlog
from fastapi import APIRouter

from app.schemas.grocery import StoreDimensionOut
from app.services import grocery as svc

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/dim-stores", tags=["dim-stores"])


@router.get("", response_model=list[StoreDimensionOut])
def list_dim_stores():
    """Return the store dimension rows.

    Reference data for the stores in the grocery dataset. The full
    payload is returned as a flat array (no pagination). Sorted by
    ``store_id``.

    Fields:
    - ``store_id``: integer store id
    - ``store_name``: display name
    - ``street`` (street name, no house number), ``subdivision``,
      ``city``, ``region``: location details; null for a chain without
      places
    - ``zip``, ``county_fips``: 5-character zero-padded identifier
      strings, or null
    - ``trade_area_profile``: the store's profile, for example
      ``suburban-family``, ``urban-dense`` or ``value-market``
    - ``sqft``: store square footage
    - ``open_date``: first day the store trades; ``close_date``: first
      day it no longer trades, null while it trades
    - ``base_daily_revenue``: simulation engine baseline parameter
    - ``address``: the street, kept for clients written before
      ``street`` existed
    """
    return svc.get_dim_stores()
