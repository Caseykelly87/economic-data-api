"""The freshness target: data through yesterday (America/Chicago) once
the cut-off has passed, the day before that until then. Instants are
given in UTC so the daylight-saving changes are explicit: Chicago is
UTC-6 in winter (CST) and UTC-5 in summer (CDT)."""
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from app.services import freshness_target
from app.services.freshness_target import (
    ON_TARGET_CUTOFF_LOCAL,
    is_on_target,
    target_data_through,
)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_the_cutoff_is_nine_in_the_morning_in_chicago():
    assert ON_TARGET_CUTOFF_LOCAL == time(9, 0)
    assert freshness_target.TARGET_ZONE == ZoneInfo("America/Chicago")


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # Winter (UTC-6): 09:00 local is 15:00 UTC.
        (utc(2026, 1, 15, 14, 59), date(2026, 1, 13)),
        (utc(2026, 1, 15, 15, 0), date(2026, 1, 14)),
        (utc(2026, 1, 15, 23, 59), date(2026, 1, 14)),
        # Summer (UTC-5): 09:00 local is 14:00 UTC.
        (utc(2026, 7, 15, 13, 59), date(2026, 7, 13)),
        (utc(2026, 7, 15, 14, 0), date(2026, 7, 14)),
        # Spring forward, Sunday 2026-03-08 (02:00 CST becomes 03:00 CDT, 08:00 UTC).
        (utc(2026, 3, 7, 14, 59), date(2026, 3, 5)),
        (utc(2026, 3, 7, 15, 0), date(2026, 3, 6)),      # 09:00 CST on the 7th
        (utc(2026, 3, 8, 7, 59), date(2026, 3, 6)),      # 01:59 CST on the 8th
        (utc(2026, 3, 8, 8, 0), date(2026, 3, 6)),       # 03:00 CDT, the changed hour
        (utc(2026, 3, 8, 13, 59), date(2026, 3, 6)),     # 08:59 CDT
        (utc(2026, 3, 8, 14, 0), date(2026, 3, 7)),      # 09:00 CDT, one hour earlier in UTC
        # Fall back, Sunday 2026-11-01 (02:00 CDT becomes 01:00 CST, 07:00 UTC).
        (utc(2026, 10, 31, 13, 59), date(2026, 10, 29)),
        (utc(2026, 10, 31, 14, 0), date(2026, 10, 30)),  # 09:00 CDT
        (utc(2026, 11, 1, 5, 59), date(2026, 10, 30)),   # 00:59 CDT
        (utc(2026, 11, 1, 7, 0), date(2026, 10, 30)),    # 01:00 CST, the repeated hour
        (utc(2026, 11, 1, 14, 59), date(2026, 10, 30)),  # 08:59 CST
        (utc(2026, 11, 1, 15, 0), date(2026, 10, 31)),   # 09:00 CST, one hour later in UTC
        # The Chicago date, not the UTC date, decides the day.
        (utc(2026, 1, 15, 3, 0), date(2026, 1, 13)),     # 21:00 CST on the 14th
        (utc(2026, 7, 15, 3, 0), date(2026, 7, 13)),     # 22:00 CDT on the 14th
        (utc(2026, 1, 1, 5, 59), date(2025, 12, 30)),    # 23:59 CST on 31 Dec
        # Month and year ends.
        (utc(2026, 1, 1, 15, 0), date(2025, 12, 31)),
        (utc(2026, 3, 1, 14, 59), date(2026, 2, 27)),
        (utc(2028, 3, 1, 15, 0), date(2028, 2, 29)),     # leap day
    ],
)
def test_target_data_through(now, expected):
    assert target_data_through(now) == expected


def test_an_instant_in_another_zone_means_the_same_moment():
    chicago = ZoneInfo("America/Chicago")
    assert target_data_through(datetime(2026, 7, 15, 8, 59, tzinfo=chicago)) == date(2026, 7, 13)
    assert target_data_through(datetime(2026, 7, 15, 9, 0, tzinfo=chicago)) == date(2026, 7, 14)
    tokyo = ZoneInfo("Asia/Tokyo")  # 23:00 on the 15th is 09:00 CDT
    assert target_data_through(datetime(2026, 7, 15, 23, 0, tzinfo=tokyo)) == date(2026, 7, 14)


def test_a_naive_time_is_refused():
    with pytest.raises(ValueError, match="time zone"):
        target_data_through(datetime(2026, 1, 15, 15, 0))


def test_on_target_at_the_target_and_after():
    now = utc(2026, 1, 15, 15, 0)  # target 2026-01-14
    assert is_on_target(date(2026, 1, 14), now) is True
    assert is_on_target(date(2026, 1, 15), now) is True
    assert is_on_target(date(2026, 1, 13), now) is False


def test_the_target_relaxes_by_a_day_until_the_cutoff():
    data_through = date(2026, 1, 13)
    assert is_on_target(data_through, utc(2026, 1, 15, 14, 59)) is True
    assert is_on_target(data_through, utc(2026, 1, 15, 15, 0)) is False


def test_no_data_is_never_on_target():
    assert is_on_target(None, utc(2026, 1, 15, 15, 0)) is False
