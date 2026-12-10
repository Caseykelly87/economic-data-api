"""Three ways to the same page summaries: the dbt serving marts, the
landing tables and the bundled files give identical payloads on the
frozen window, and the API says which one answered.

The marts are the ETL's own build of the frozen window
(tests/fixtures/marts, loaded by grocery_db.load_marts). Every request
the portal makes is compared: the three index summaries, every store
and every department page (ids read from the data), the default
exceptions page, plus the exceptions parameters the API accepts. The
landing answer is forced by making the mart read report the mart as
unavailable, which is what a missing, unreadable or stale mart does;
the tests further down produce those states for real.
"""
from collections.abc import Iterator
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import settings
from app.main import app
from app.services import grocery_source, mart_summaries, response_cache, summaries
from tests.integration import grocery_db

_DIMS = pd.read_parquet(grocery_db.FIXTURES / "dim_stores.parquet")
_LAST_DATE = max(pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")["date"])
_OPENED = _DIMS["open_date"].map(str) <= _LAST_DATE.isoformat()
# The stores open by the last date have pages; the chain's later stores do not.
STORE_IDS = sorted(int(s) for s in _DIMS.loc[_OPENED, "store_id"])
NOT_YET_OPEN = sorted(int(s) for s in _DIMS.loc[~_OPENED, "store_id"])
DEPARTMENT_IDS = sorted(
    int(d)
    for d in pd.read_parquet(grocery_db.FIXTURES / "department_daily_metrics.parquet")[
        "department_id"
    ].unique()
)

PORTAL_PATHS = [
    "/summary/dashboard",
    "/summary/stores",
    *[f"/summary/stores/{s}" for s in STORE_IDS],
    "/summary/departments",
    *[f"/summary/departments/{d}" for d in DEPARTMENT_IDS],
    "/summary/exceptions",
]
EXCEPTIONS_PARAMETERS = [
    "/summary/exceptions?start_date=2025-06-01&end_date=2025-06-30",
    "/summary/exceptions?start_date=2025-06-01",
    "/summary/exceptions?end_date=2024-01-31",
    "/summary/exceptions?limit=25&offset=50",
    "/summary/exceptions?limit=7&offset=470",
    "/summary/exceptions?start_date=2025-01-01&end_date=2025-06-30&limit=10&offset=5",
    "/summary/exceptions?offset=1000",
    "/summary/exceptions?start_date=2030-01-01",
    "/summary/exceptions?severity=critical",
    "/summary/exceptions?severity=warning&limit=10&offset=5",
    "/summary/exceptions?rule_id=revenue_band",
    "/summary/exceptions?store_id=3",
    "/summary/exceptions?store_id=3&severity=info&rule_id=labor_pct_band",
    "/summary/exceptions?severity=critical&start_date=2025-06-01&end_date=2025-09-30&limit=4",
    "/summary/exceptions?store_id=3&limit=5&offset=1000",
    "/summary/exceptions?rule_id=no_such_rule",
    "/summary/exceptions?store_id=999",
    "/summary/exceptions?store_id=-1",
    "/summary/exceptions?store_id=99999999999999999999999",
]
NOT_FOUND = [
    f"/summary/stores/{max(_DIMS['store_id']) + 1}",
    *[f"/summary/stores/{s}" for s in NOT_YET_OPEN],
    f"/summary/departments/{max(DEPARTMENT_IDS) + 1}",
]
ENVELOPE = ("freshness", "served_from")


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.clear()
    response_cache.clear()
    with TestClient(app) as c:
        yield c
    response_cache.clear()


def _figures(body: dict) -> dict:
    return {k: v for k, v in body.items() if k not in ENVELOPE}


def _get(client, path, status=200) -> dict:
    resp = client.get(path)
    assert resp.status_code == status, resp.text
    return resp.json()


def _unavailable(*_args, **_kwargs):
    raise mart_summaries.MartUnavailable("any", "forced by the test")


def _from_landing(client, monkeypatch, path, status=200) -> dict:
    with monkeypatch.context() as m:
        m.setattr(mart_summaries, "_read", _unavailable)
        response_cache.clear()
        return _get(client, path, status)


def _from_files(client, monkeypatch, path, status=200) -> dict:
    with monkeypatch.context() as m:
        m.setattr(settings, "DATABASE_URL", None)
        grocery_source.reset()
        response_cache.clear()
        return _get(client, path, status)


@pytest.mark.parametrize("path", PORTAL_PATHS + EXCEPTIONS_PARAMETERS)
def test_mart_landing_and_files_give_the_same_figures(client, use_database, monkeypatch, path):
    mart = _get(client, path)
    landing = _from_landing(client, monkeypatch, path)
    files = _from_files(client, monkeypatch, path)
    assert (mart["served_from"], landing["served_from"], files["served_from"]) == (
        "mart", "landing", "fixture",
    )
    assert mart["freshness"]["source"] == landing["freshness"]["source"] == "database"
    assert files["freshness"]["source"] == "fixture"
    assert _figures(mart) == _figures(landing)
    assert _figures(mart) == _figures(files)


def test_the_mart_filters_the_page_and_keeps_every_filter_option(client, use_database):
    whole = _get(client, "/summary/exceptions?limit=1")
    body = _get(client, "/summary/exceptions?store_id=3&severity=info&limit=2")
    assert body["served_from"] == "mart"
    assert 2 < body["total"] < whole["total"]
    assert (body["returned"], body["truncated"]) == (2, True)
    assert {(i["store_id"], i["severity_level"]) for i in body["items"]} == {(3, "info")}
    for key in ("window", "severity_counts", "rule_ids", "store_ids", "store_days"):
        assert body[key] == whole[key]
    empty = _get(client, "/summary/exceptions?rule_id=no_such_rule")
    assert (empty["served_from"], empty["total"], empty["items"]) == ("mart", 0, [])
    assert empty["store_ids"] == whole["store_ids"]


@pytest.mark.parametrize("path", NOT_FOUND)
def test_an_unknown_id_is_404_from_all_three(client, use_database, monkeypatch, path):
    assert _get(client, path, 404) == _from_landing(client, monkeypatch, path, 404)
    assert _get(client, path, 404) == _from_files(client, monkeypatch, path, 404)


def test_the_portal_paths_cover_every_store_and_department(client, use_database):
    stores = _get(client, "/summary/stores")["stores"]
    departments = _get(client, "/summary/departments")["departments"]
    assert [s["store_id"] for s in stores] == STORE_IDS
    assert [d["department_id"] for d in departments] == DEPARTMENT_IDS


def test_each_summary_reads_its_mart_with_one_statement(client, use_database):
    """One round trip per request once the data state is known: the
    state statement, then the mart statement."""
    from sqlalchemy import event

    from app.db.session import get_engine

    for path in ["/summary/dashboard", "/summary/stores", f"/summary/stores/{STORE_IDS[0]}",
                 "/summary/departments", f"/summary/departments/{DEPARTMENT_IDS[0]}",
                 "/summary/exceptions", "/summary/exceptions?limit=5"]:
        response_cache.clear()
        client.get("/freshness")  # builds the engine
        statements: list[str] = []

        def record(conn, cursor, statement, *_args, statements=statements):
            statements.append(statement)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", record)
        try:
            assert _get(client, path)["served_from"] == "mart"
        finally:
            event.remove(engine, "before_cursor_execute", record)
        marts = [s for s in statements if "marts." in s]
        assert len(marts) == 1, path
        assert len(statements) == 2, (path, statements)


# ---------------------------------------------------------------------------
# When the mart cannot answer
# ---------------------------------------------------------------------------


@pytest.fixture
def restore_marts(grocery_engine) -> Iterator[None]:
    yield
    with grocery_engine.connect() as conn:
        run_id = conn.execute(text("SELECT max(run_id) FROM ops.pipeline_runs")).scalar_one()
    grocery_db.load_marts(grocery_engine, run_id)


@pytest.mark.parametrize(
    ("mart", "path"),
    [
        ("dashboard_summary", "/summary/dashboard"),
        ("store_summary", "/summary/stores"),
        ("store_summary", f"/summary/stores/{STORE_IDS[-1]}"),
        ("department_summary", "/summary/departments"),
        ("department_summary", f"/summary/departments/{DEPARTMENT_IDS[-1]}"),
        ("exception_list", "/summary/exceptions"),
    ],
)
def test_a_missing_mart_is_answered_from_the_landing_tables(
    client, use_database, restore_marts, monkeypatch, mart, path
):
    """The API deploys before the first build that creates the marts."""
    with use_database.begin() as conn:
        conn.execute(text(f"DROP TABLE marts.{mart}"))
    body = _get(client, path)
    assert body["served_from"] == "landing"
    assert body["freshness"]["source"] == "database"
    assert _figures(body) == _figures(_from_files(client, monkeypatch, path))


def test_the_previous_department_mart_is_answered_from_the_landing_tables(
    client, use_database, restore_marts, monkeypatch
):
    """Until the first build of this release, the database still holds
    the earlier department_summary (window and month rows)."""
    with use_database.begin() as conn:
        conn.execute(text("DROP TABLE marts.department_summary"))
        conn.execute(
            text(
                "CREATE TABLE marts.department_summary (period_grain text, period_month date, "
                "period_start date, period_end date, department_id integer, "
                "net_sales double precision)"
            )
        )
    for path in ["/summary/departments", f"/summary/departments/{DEPARTMENT_IDS[0]}"]:
        body = _get(client, path)
        assert body["served_from"] == "landing"
        assert _figures(body) == _figures(_from_files(client, monkeypatch, path))


def test_a_new_day_before_the_build_is_answered_from_the_landing_tables(
    client, use_database, restore_canonical
):
    before = _get(client, "/summary/dashboard")
    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=date(2026, 1, 1), date_to=date(2026, 1, 1))
        df = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
        df = df[df["date"] == date(2025, 12, 31)].copy()
        df["date"] = date(2026, 1, 1)
        grocery_db.insert_daily(conn, "store_daily_metrics", df, run_id)
    after = _get(client, "/summary/dashboard")
    assert before["served_from"] == "mart"
    assert after["served_from"] == "landing"
    assert after["window"]["end"] == "2026-01-01"
    assert after["totals"]["total_sales"] > before["totals"]["total_sales"]


def test_an_old_date_loaded_again_after_the_build_is_answered_from_the_landing_tables(
    client, use_database, restore_canonical
):
    """The window end does not move, but the mart no longer reflects the
    landing rows: its source_load_id is behind the new run."""
    day = date(2024, 2, 12)
    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=day, date_to=day)
        df = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
        df = df[df["date"] == day].copy()
        df["total_sales"] = df["total_sales"] + 1
        grocery_db.insert_daily(conn, "store_daily_metrics", df, run_id)
    body = _get(client, "/summary/dashboard")
    assert body["served_from"] == "landing"
    point = next(p for p in body["daily_trend"] if p["date"] == day.isoformat())
    stores = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
    expected = stores[stores["date"] == day]["total_sales"].sum() + len(df)
    assert point["total_sales"] == pytest.approx(expected, abs=0.005)


def _reload_with_store_raised(engine, day, store_id, amount) -> int:
    """Load ``day`` again under a new run with one store's sales raised."""
    with engine.begin() as conn:
        run_id = grocery_db.record_run(conn, date_from=day, date_to=day)
        df = pd.read_parquet(grocery_db.FIXTURES / "store_daily_metrics.parquet")
        df = df[df["date"] == day].copy()
        df.loc[df["store_id"] == store_id, "total_sales"] += amount
        grocery_db.insert_daily(conn, "store_daily_metrics", df, run_id)
    return run_id


def _rebuilt(engine, run_id, *marts) -> None:
    """What a build leaves behind for the marts it got through: their
    rows in marts.mart_builds (and, for the table marts, every row)
    reflect ``run_id``. The others keep the load they were built from."""
    grocery_db.record_builds(engine, run_id, *marts)
    with engine.begin() as conn:
        for mart in marts:
            if mart != "exception_list":
                conn.execute(
                    text(f"UPDATE marts.{mart} SET source_load_id = :run"), {"run": run_id}
                )


def _rows_say(engine, run_id, *marts) -> None:
    """Set the per-row source_load_id only, leaving marts.mart_builds as
    it was."""
    with engine.begin() as conn:
        for mart in marts:
            conn.execute(text(f"UPDATE marts.{mart} SET source_load_id = :run"), {"run": run_id})


def test_serving_marts_behind_the_latest_load_are_answered_from_the_landing_tables(
    client, use_database, restore_canonical
):
    """A build that rebuilt store_day, department_summary and
    exception_list and then stopped (a failing test skips the rest)
    after an existing date was loaded again. The window end has not
    moved and store_day is current, but dashboard_summary and
    store_summary still hold the old figures: they must not be served
    as the mart."""
    day = date(2025, 6, 15)
    before = _get(client, "/summary/dashboard")
    run_id = _reload_with_store_raised(use_database, day, STORE_IDS[0], 1000)
    # store_day was rebuilt too; the API no longer reads it.
    _rebuilt(use_database, run_id, "department_summary", "exception_list")
    response_cache.clear()

    dashboard = _get(client, "/summary/dashboard")
    assert dashboard["served_from"] == "landing"
    assert dashboard["totals"]["total_sales"] == pytest.approx(
        before["totals"]["total_sales"] + 1000, abs=0.005
    )
    assert _get(client, "/summary/stores")["served_from"] == "landing"
    assert _get(client, f"/summary/stores/{STORE_IDS[0]}")["served_from"] == "landing"
    assert _get(client, "/summary/departments")["served_from"] == "mart"
    assert _get(client, "/summary/exceptions")["served_from"] == "mart"

    health = _get(client, "/health")["grocery_pipeline"]
    assert health["served_from"] == "landing"
    assert health["marts"]["dashboard_summary"]["current"] is False
    assert health["marts"]["store_summary"]["current"] is False
    assert health["marts"]["department_summary"]["current"] is True
    assert health["marts"]["exception_list"]["current"] is True


def test_a_mart_is_judged_by_its_build_row_not_by_its_rows(
    client, use_database, restore_canonical
):
    """marts.mart_builds is the one record of what a mart reflects. Rows
    that name the latest load do not make a mart current when its build
    row is behind (exception_list no longer carries the column at all)."""
    day = date(2025, 6, 15)
    run_id = _reload_with_store_raised(use_database, day, STORE_IDS[0], 1000)
    _rows_say(use_database, run_id, "dashboard_summary", "store_summary", "department_summary")
    response_cache.clear()
    for path in ["/summary/dashboard", "/summary/stores", "/summary/departments"]:
        assert _get(client, path)["served_from"] == "landing", path
    health = _get(client, "/health")["grocery_pipeline"]
    assert health["served_from"] == "landing"
    assert not any(m["current"] for name, m in health["marts"].items() if name != "dim_store")


def test_a_mart_with_no_build_row_is_answered_from_the_landing_tables(
    client, use_database, restore_marts
):
    """A mart never built by a release that writes marts.mart_builds."""
    with use_database.begin() as conn:
        conn.execute(text("DELETE FROM marts.mart_builds WHERE mart_name = 'dashboard_summary'"))
    assert _get(client, "/summary/dashboard")["served_from"] == "landing"
    assert _get(client, "/summary/stores")["served_from"] == "mart"
    marts = _get(client, "/health")["grocery_pipeline"]["marts"]
    assert marts["dashboard_summary"] == {**marts["dashboard_summary"], "current": False}
    assert marts["store_summary"]["current"] is True


def test_without_the_build_table_each_mart_is_judged_by_its_own_rows(
    client, use_database, restore_marts, restore_canonical, monkeypatch
):
    """The API deploys before the ETL's first build that creates
    marts.mart_builds: the marts of the earlier release still carry
    source_load_id on every row, and that check still decides."""
    with use_database.begin() as conn:
        conn.execute(text("DROP TABLE marts.mart_builds"))
        # exception_list as the earlier release built it.
        conn.execute(text("ALTER TABLE marts.exception_list ADD COLUMN source_load_id bigint"))
        conn.execute(text(
            "UPDATE marts.exception_list SET source_load_id = "
            "(SELECT max(run_id) FROM ops.pipeline_runs)"
        ))
    for path in PORTAL_PATHS:
        assert _get(client, path)["served_from"] == "mart", path
    assert _get(client, "/health")["grocery_pipeline"]["served_from"] == "mart"

    day = date(2025, 6, 15)
    run_id = _reload_with_store_raised(use_database, day, STORE_IDS[0], 1000)
    _rows_say(use_database, run_id, "department_summary", "exception_list")
    response_cache.clear()
    assert _get(client, "/summary/dashboard")["served_from"] == "landing"
    assert _get(client, "/summary/departments")["served_from"] == "mart"
    assert _get(client, "/summary/exceptions")["served_from"] == "mart"
    marts = _get(client, "/health")["grocery_pipeline"]["marts"]
    assert [marts[m]["current"] for m in grocery_db.SERVING_MARTS] == [False, False, True, True]


def test_marts_built_before_source_load_id_are_answered_from_the_landing_tables(
    client, use_database, restore_marts, monkeypatch
):
    """A database whose last build predates both the build table and the
    column: not current."""
    marts = ["dashboard_summary", "store_summary", "department_summary", "exception_list"]
    with use_database.begin() as conn:
        conn.execute(text("DROP TABLE marts.mart_builds"))
        for mart in marts:
            conn.execute(text(f"ALTER TABLE marts.{mart} DROP COLUMN IF EXISTS source_load_id"))
    for path in PORTAL_PATHS:
        body = _get(client, path)
        assert body["served_from"] == "landing", path
    health = _get(client, "/health")["grocery_pipeline"]
    assert health["served_from"] == "landing"
    assert [health["marts"][m]["current"] for m in marts] == [False] * len(marts)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(response_cache, "clock", fake)
    return fake


def test_landing_answers_are_cached_for_a_short_time(client, use_database, clock):
    """While the marts are behind, each summary is computed from the
    landing tables at most once per LANDING_TTL_SECONDS, not on every
    request."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mart_summaries, "_read", _unavailable)
        first = _get(client, "/summary/stores")
        clock.now += summaries.LANDING_TTL_SECONDS - 1
        again = _get(client, "/summary/stores")
        assert response_cache.stats()["hits"] == 1
        assert again["served_from"] == first["served_from"] == "landing"
        clock.now += 2
        _get(client, "/summary/stores")
        assert response_cache.stats()["hits"] == 1


def test_a_mart_that_becomes_current_is_served_within_the_ttl(
    client, use_database, restore_canonical, clock
):
    """Load, then a request answered from landing, then the build: the
    mart answers once the landing entry has expired."""
    day = date(2025, 6, 15)
    run_id = _reload_with_store_raised(use_database, day, STORE_IDS[0], 0)
    assert _get(client, "/summary/dashboard")["served_from"] == "landing"
    _rebuilt(use_database, run_id, "dashboard_summary")
    clock.now += 1
    assert _get(client, "/summary/dashboard")["served_from"] == "landing"
    clock.now += summaries.LANDING_TTL_SECONDS
    assert _get(client, "/summary/dashboard")["served_from"] == "mart"


def test_a_newer_load_is_seen_at_once_even_with_a_cached_landing_answer(
    client, use_database, restore_canonical, clock
):
    day = date(2025, 6, 15)
    _reload_with_store_raised(use_database, day, STORE_IDS[0], 0)
    before = _get(client, "/summary/dashboard")
    assert before["served_from"] == "landing"
    _reload_with_store_raised(use_database, day, STORE_IDS[0], 500)
    after = _get(client, "/summary/dashboard")
    assert after["served_from"] == "landing"
    assert after["totals"]["total_sales"] == pytest.approx(
        before["totals"]["total_sales"] + 500, abs=0.005
    )


def test_mart_answers_are_cached_until_the_next_run(client, use_database, clock):
    _get(client, "/summary/stores")
    clock.now += 10 * summaries.LANDING_TTL_SECONDS
    assert _get(client, "/summary/stores")["served_from"] == "mart"
    assert response_cache.stats()["hits"] == 1


def test_a_finished_run_invalidates_even_with_the_same_id(client, use_database, restore_canonical):
    """A run row goes from running to succeeded when the job ends; the
    cache must not keep what it built while the run was still writing."""
    with use_database.begin() as conn:
        run_id = grocery_db.record_run(conn, status="running", finished=False)
    client.get("/summary/stores")
    with use_database.begin() as conn:
        conn.execute(
            text("UPDATE ops.pipeline_runs SET status = 'succeeded', finished_at = now() "
                 "WHERE run_id = :id"),
            {"id": run_id},
        )
    misses = response_cache.stats()["misses"]
    body = client.get("/summary/stores").json()
    assert response_cache.stats()["misses"] == misses + 1
    assert body["freshness"]["last_run"]["status"] == "succeeded"


GRANTLESS = "api_no_mart_grant_test"


def test_marts_without_a_grant_are_answered_from_the_landing_tables(
    client, grocery_engine, monkeypatch
):
    """dbt recreates the mart tables, which drops their grants unless
    default privileges are set. The summaries must then come from the
    landing tables, and nothing may switch to the files."""
    from pydantic import SecretStr

    from app.db import session as session_module

    # The role logs in with the test database's own password: a server that
    # asks for one over TCP (the CI service container) refuses a role without.
    password = grocery_engine.url.password
    quoted = (password or "").replace("'", "''")
    password_clause = f" PASSWORD '{quoted}'" if password else ""
    with grocery_engine.begin() as conn:
        conn.execute(text(f"DROP ROLE IF EXISTS {GRANTLESS}"))
        conn.execute(text(f"CREATE ROLE {GRANTLESS} LOGIN{password_clause}"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA grocery, ops, marts TO {GRANTLESS}"))
        conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops TO {GRANTLESS}"))
    url = grocery_engine.url.set(username=GRANTLESS)
    monkeypatch.setattr(
        settings, "DATABASE_URL", SecretStr(url.render_as_string(hide_password=False))
    )
    session_module.get_engine.cache_clear()
    grocery_source.reset()
    try:
        bodies = {path: _get(client, path) for path in PORTAL_PATHS[:4]}
    finally:
        session_module.get_engine().dispose()
        session_module.get_engine.cache_clear()
        grocery_source.reset()
        with grocery_engine.begin() as conn:
            conn.execute(text(f"DROP OWNED BY {GRANTLESS}"))
            conn.execute(text(f"DROP ROLE {GRANTLESS}"))
    for path, body in bodies.items():
        assert (body["served_from"], body["freshness"]["source"]) == ("landing", "database")
        assert _figures(body) == _figures(_from_files(client, monkeypatch, path))


def test_landing_lists_trade_areas_in_the_marts_profile_order(
    client, use_database, restore_canonical
):
    """The mart orders trade areas by the ETL's profiles file. The landing
    fallback takes that order from the dashboard mart's rows (current or
    not), so a fourth profile ordered first in the file comes first from
    both, with no code change."""
    new = "rural-town"
    with use_database.begin() as conn:
        conn.execute(
            text("UPDATE grocery.dim_stores SET trade_area_profile = :p "
                 "WHERE store_id BETWEEN 21 AND 24"),
            {"p": new},
        )
        # What the next build writes: the new profile first in display order.
        conn.execute(text("UPDATE marts.dashboard_summary SET sort_order = sort_order + 1 "
                          "WHERE section = 'trade_area'"))
        conn.execute(text(
            "INSERT INTO marts.dashboard_summary (section, trade_area_profile, sort_order) "
            "VALUES ('trade_area', :p, 1)"
        ), {"p": new})
        mart_order = conn.execute(text(
            "SELECT trade_area_profile FROM marts.dashboard_summary "
            "WHERE section = 'trade_area' ORDER BY sort_order"
        )).scalars().all()
    _reload_with_store_raised(use_database, date(2025, 6, 15), STORE_IDS[0], 0)
    response_cache.clear()
    body = _get(client, "/summary/dashboard")
    assert body["served_from"] == "landing"
    assert [a["trade_area_profile"] for a in body["trade_areas"]] == mart_order
    assert mart_order[0] == new
