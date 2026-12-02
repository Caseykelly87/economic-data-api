"""Comparison periods: the rule the portal's dashboard uses, now computed
by the API. Each case is one sentence of the rule."""
from datetime import date

from app.services.periods import Period, compute_periods


def p(start: str, end: str) -> Period:
    return Period(date.fromisoformat(start), date.fromisoformat(end))


def periods(start: str, end: str):
    return compute_periods(date.fromisoformat(start), date.fromisoformat(end))


def test_two_full_years_compare_the_last_quarter_with_the_one_before_and_a_year_earlier():
    result = periods("2024-01-01", "2025-12-31")
    assert result is not None
    assert result.recent == p("2025-10-01", "2025-12-31")
    assert result.pop == p("2025-07-01", "2025-09-30")
    assert result.yoy == p("2024-10-01", "2024-12-31")


def test_a_window_ending_mid_month_drops_that_month():
    result = periods("2024-01-01", "2026-01-15")
    assert result is not None
    assert result.recent == p("2025-10-01", "2025-12-31")


def test_one_year_of_data_has_no_year_over_year():
    result = periods("2025-01-01", "2025-12-31")
    assert result is not None
    assert result.pop == p("2025-07-01", "2025-09-30")
    assert result.yoy is None


def test_short_windows_use_half_the_complete_months():
    result = periods("2024-01-15", "2024-03-31")
    assert result is not None
    assert result.recent == p("2024-03-01", "2024-03-31")
    assert result.pop == p("2024-02-01", "2024-02-29")


def test_a_comparison_that_starts_before_the_window_is_dropped():
    result = periods("2024-01-15", "2024-02-29")
    assert result is not None
    assert result.recent == p("2024-02-01", "2024-02-29")
    assert result.pop is None


def test_less_than_two_complete_months_uses_the_whole_window():
    result = periods("2024-01-01", "2024-01-20")
    assert result is not None
    assert result.recent == p("2024-01-01", "2024-01-20")
    assert result.pop is None and result.yoy is None


def test_no_window_no_periods():
    assert compute_periods(None, None) is None
    assert periods("2025-01-02", "2025-01-01") is None
