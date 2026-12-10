"""Average labor cost is the mean of the store-day values in the range,
computed exactly as the API on main computes it: the pandas mean of the
column in (date, store_id) order, rounded to 6 decimals.

Labor values have 4 decimals and a range has one per store-day, so the
mean regularly ends in a 5 at the 7th decimal. Which way that rounds is
decided by the last bit of the float sum, so the sum must be taken over
the same values in the same order every time, whatever the source.
"""
from datetime import date, timedelta

import pandas as pd
import pytest

from app.services import grocery as svc

FRAME = pd.read_parquet("app/fixtures/store_daily_metrics.parquet")


def _ranges():
    days = sorted(FRAME["date"].unique())
    out = [(d, d) for d in days]
    for year in (2024, 2025):
        for month in range(1, 13):
            first = date(year, month, 1)
            last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
            out.append((first, last))
    out.append((date(2024, 1, 1), date(2025, 12, 31)))
    return out


RANGES = _ranges()


def reference(start, end):
    """What /dashboard-summary on main returned."""
    rows = FRAME[(FRAME["date"] >= start) & (FRAME["date"] <= end)]
    return round(float(rows["labor_cost_pct"].mean(skipna=True)), 6)


def test_every_day_month_and_the_window_match_the_reference():
    wrong = [
        (s, e) for s, e in RANGES
        if svc.get_dashboard_summary(start_date=s, end_date=e).average_labor_cost_pct
        != reference(s, e)
    ]
    assert wrong == []


@pytest.mark.parametrize("start", [date(2025, 9, 16)])
def test_a_known_tie(start):
    """2025-09-16 (24 stores): the exact mean is 0.1192125; the reference
    gives 0.119212."""
    summary = svc.get_dashboard_summary(start_date=start, end_date=start)
    assert summary.average_labor_cost_pct == reference(start, start) == 0.119212
