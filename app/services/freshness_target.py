"""The freshness target for the grocery data.

The daily job loads yesterday's business date (America/Chicago) in the
morning. Once ON_TARGET_CUTOFF_LOCAL has passed, the data should reach
yesterday; before it, the day before yesterday is still on target. Pure
functions of the clock, so the boundaries are testable without a
database.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.services.summaries import CHICAGO

TARGET_ZONE = CHICAGO

# The local time of day by which the day's run window has passed.
ON_TARGET_CUTOFF_LOCAL = time(9, 0)


def target_data_through(now: datetime) -> date:
    """The date the data should reach at ``now`` (a time zone aware
    instant): yesterday in Chicago once the cut-off has passed, the day
    before yesterday until then."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must carry a time zone")
    local = now.astimezone(TARGET_ZONE)
    days_back = 1 if local.time() >= ON_TARGET_CUTOFF_LOCAL else 2
    return local.date() - timedelta(days=days_back)


def is_on_target(data_through: date | None, now: datetime) -> bool:
    """True when the data reaches the target date; no data is never on
    target."""
    return data_through is not None and data_through >= target_data_through(now)
