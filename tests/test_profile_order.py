"""The order of the dashboard's trade areas is data, not code.

The ETL's dashboard mart orders trade areas by the display_order of its
profiles file (config/profiles/trade_area_profiles.csv), then any
profile the file does not list, alphabetically. In file mode the API
reads the same file, bundled with the fixtures as
app/fixtures/trade_area_profiles.csv or placed next to a live store
dimension, so a fourth profile, or a new first one, needs a data
change and no code change. (Database mode: tests/integration.)
"""
import pandas as pd
import pytest

from app.core.config import settings
from app.services import response_cache

NEW = "rural-town"


@pytest.fixture
def four_profiles(tmp_path, monkeypatch):
    """The bundled data with stores 21 to 24 moved to a fourth profile,
    the store dimension served from ``tmp_path``."""
    dims = pd.read_parquet(f"{settings.GROCERY_FIXTURES_DIR}/dim_stores.parquet")
    dims.loc[dims["store_id"].between(21, 24), "trade_area_profile"] = NEW
    dims.to_parquet(tmp_path / "dim_stores.parquet", index=False)
    monkeypatch.setattr(settings, "DIM_STORES_PATH", str(tmp_path / "dim_stores.parquet"))
    response_cache.clear()
    yield tmp_path
    response_cache.clear()


def _order(client) -> list[str]:
    return [a["trade_area_profile"] for a in client.get("/summary/dashboard").json()["trade_areas"]]


def _profiles(folder, rows) -> None:
    lines = ["trade_area_profile,display_order"] + [f"{p},{n}" for p, n in rows]
    (folder / "trade_area_profiles.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_the_bundled_order_is_the_profiles_file(client):
    bundled = pd.read_csv(f"{settings.GROCERY_FIXTURES_DIR}/trade_area_profiles.csv")
    expected = list(bundled.sort_values("display_order")["trade_area_profile"])
    assert _order(client) == expected


def test_a_fourth_profile_ordered_first_comes_first(client, four_profiles):
    _profiles(four_profiles, [(NEW, 0), ("suburban-family", 1), ("urban-dense", 2),
                              ("value-market", 3)])
    assert _order(client) == [NEW, "suburban-family", "urban-dense", "value-market"]


def test_a_reordered_file_reorders_the_trade_areas(client, four_profiles):
    _profiles(four_profiles, [("value-market", 1), (NEW, 2), ("urban-dense", 3),
                              ("suburban-family", 4)])
    assert _order(client) == ["value-market", NEW, "urban-dense", "suburban-family"]


def test_a_profile_the_file_does_not_list_comes_last(client, four_profiles):
    """No file next to the live dimension: the bundled file decides, and a
    profile it does not list follows the listed ones, as in the mart."""
    assert _order(client) == ["suburban-family", "urban-dense", "value-market", NEW]
