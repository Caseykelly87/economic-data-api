from datetime import date

from fastapi import HTTPException


def check_date_range(start_date: date | None, end_date: date | None) -> None:
    """Reject a range that ends before it starts (HTTP 400). Either bound
    may be omitted."""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=400, detail="start_date must be on or before end_date.")
