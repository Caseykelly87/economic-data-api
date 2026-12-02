"""Comparison periods for the page summaries.

The same rule the portal's dashboard has always used, so its deltas do
not change meaning when the numbers move to the API:

- recent: the latest three complete months of the window. A month is
  complete when the data reaches its last day.
- pop: the same number of months immediately before recent.
- yoy: the same calendar months one year before recent.

Windows with fewer than six complete months shrink recent to half the
window; a window with fewer than two complete months gets recent = the
whole window and no comparisons. A comparison that would start before
the first date of the window is None.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

RECENT_MONTHS = 3


@dataclass(frozen=True)
class Period:
    start: date
    end: date


@dataclass(frozen=True)
class Periods:
    recent: Period
    pop: Period | None
    yoy: Period | None


def _month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def _first_day(index: int) -> date:
    return date(index // 12, index % 12 + 1, 1)


def _last_day(index: int) -> date:
    year, month = index // 12, index % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def _months(first: int, last: int) -> Period:
    return Period(_first_day(first), _last_day(last))


def compute_periods(window_start: date | None, window_end: date | None) -> Periods | None:
    if window_start is None or window_end is None or window_end < window_start:
        return None
    end_index = _month_index(window_end)
    if window_end != _last_day(end_index):
        end_index -= 1
    complete_end = _last_day(end_index)
    total_months = (
        0 if complete_end < window_start else end_index - _month_index(window_start) + 1
    )
    if total_months < 2:
        return Periods(recent=Period(window_start, window_end), pop=None, yoy=None)

    length = min(RECENT_MONTHS, total_months // 2)
    recent_first = end_index - (length - 1)
    recent = _months(recent_first, end_index)
    pop = _months(recent_first - length, recent_first - 1)
    yoy = _months(recent_first - 12, end_index - 12)
    return Periods(
        recent=recent,
        pop=pop if pop.start >= window_start else None,
        yoy=yoy if yoy.start >= window_start else None,
    )
