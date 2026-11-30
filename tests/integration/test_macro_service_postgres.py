"""app.services.economic run against a real PostgreSQL database.

The in-memory SQLite tests cover the query logic; these check what only
a real server shows: the raw and public_analytics schemas, ORDER BY with
LIMIT and OFFSET, and date comparisons on a DATE column.
"""
from datetime import date

from sqlalchemy.orm import Session

from app.services import economic as svc

ALL_IDS = ["AHETPI", "CPIAUCSL", "GDP", "PAYEMS", "UNRATE"]


def test_series_are_listed_in_series_id_order(pg_session: Session):
    total, items = svc.get_all_series(pg_session, limit=50, offset=0)
    assert total == 5
    assert [s.series_id for s in items] == ALL_IDS


def test_pages_of_two_cover_every_series_exactly_once(pg_session: Session):
    seen = []
    for offset in (0, 2, 4):
        total, items = svc.get_all_series(pg_session, limit=2, offset=offset)
        assert total == 5
        seen.extend(s.series_id for s in items)
    assert seen == ALL_IDS


def test_a_page_past_the_end_is_empty_but_reports_the_total(pg_session: Session):
    total, items = svc.get_all_series(pg_session, limit=2, offset=10)
    assert total == 5
    assert items == []


def test_a_series_without_a_source_keeps_it_as_none(pg_session: Session):
    _, items = svc.get_all_series(pg_session, limit=1, offset=0)
    assert items[0].series_id == "AHETPI"
    assert items[0].source is None


def test_observations_come_back_in_date_order_and_skip_malformed_dates(pg_session: Session):
    result = svc.get_series_by_id(pg_session, "CPIAUCSL")
    assert result is not None
    assert [o.observation_date for o in result.observations] == [
        date(2024, 1, 1),
        date(2024, 2, 1),
        date(2024, 3, 1),
        date(2024, 4, 1),
    ]
    assert [o.value for o in result.observations] == [310.0, 311.0, 312.0, 313.0]


def test_observation_date_bounds_are_inclusive(pg_session: Session):
    result = svc.get_series_by_id(
        pg_session, "CPIAUCSL", start_date=date(2024, 2, 1), end_date=date(2024, 3, 1)
    )
    assert result is not None
    assert [o.observation_date for o in result.observations] == [
        date(2024, 2, 1),
        date(2024, 3, 1),
    ]


def test_a_range_with_no_observations_returns_the_series_with_an_empty_list(
    pg_session: Session,
):
    result = svc.get_series_by_id(pg_session, "CPIAUCSL", start_date=date(2030, 1, 1))
    assert result is not None
    assert result.series_name == "Consumer Price Index"
    assert result.observations == []


def test_a_missing_observation_value_stays_none(pg_session: Session):
    result = svc.get_series_by_id(pg_session, "UNRATE")
    assert result is not None
    assert [o.value for o in result.observations] == [3.7, None]


def test_an_unknown_series_returns_none(pg_session: Session):
    assert svc.get_series_by_id(pg_session, "NOPE") is None


def test_inflation_groups_by_series_with_the_latest_observation(pg_session: Session):
    result = svc.get_inflation_series(pg_session)
    assert [s.series_id for s in result] == ["CPIAUCSL", "PCEPI"]
    cpi = result[0]
    assert cpi.latest_date == date(2024, 3, 1)
    assert cpi.latest_value == 312.0
    assert [o.value for o in cpi.observations] == [310.0, 311.0, 312.0]


def test_inflation_date_range_changes_the_latest_observation(pg_session: Session):
    result = svc.get_inflation_series(
        pg_session, start_date=date(2024, 1, 1), end_date=date(2024, 2, 15)
    )
    cpi = next(s for s in result if s.series_id == "CPIAUCSL")
    assert cpi.latest_date == date(2024, 2, 1)
    assert cpi.latest_value == 311.0


def test_inflation_can_be_limited_to_one_series(pg_session: Session):
    result = svc.get_inflation_series(pg_session, series_id="PCEPI")
    assert [s.series_id for s in result] == ["PCEPI"]


def test_unemployment_and_gdp_read_their_own_marts(pg_session: Session):
    labor = svc.get_unemployment_series(pg_session)
    assert [s.series_id for s in labor] == ["PAYEMS", "UNRATE"]
    assert labor[1].latest_value == 3.9
    gdp = svc.get_gdp_series(pg_session, start_date=date(2024, 1, 1))
    assert [s.series_id for s in gdp] == ["GDP"]
    assert gdp[0].observations[0].observation_date == date(2024, 1, 1)


def test_summary_lists_one_indicator_per_series_in_series_id_order(pg_session: Session):
    summary = svc.get_summary(pg_session)
    assert [i.series_id for i in summary.indicators] == ["CPIAUCSL", "GDP", "UNRATE"]
    unrate = summary.indicators[2]
    assert unrate.latest_date == date(2024, 2, 1)
    assert unrate.latest_value == 3.9
