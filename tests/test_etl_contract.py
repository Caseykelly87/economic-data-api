"""Contract tests pinning the ETL -> API boundary.

The bundled parquets at ``app/fixtures/`` are byte-identical (verified by
SHA-256) with the ETL's canonical output at ``data/processed/canonical/`` ,
the same artifacts the ETL's own ``test_sim_engine_contract.py`` exercises.
This file treats them as a fixed upstream contract and asserts that the
API's read/serve pipeline returns specific, independently-known values for
them.

A failure here means one of: the ETL changed its canonical output schema or
values, the API's read pipeline silently transformed a value, the schema
coercion regressed, or the documented response contract drifted from actual
behavior. Regenerating the fixtures and seeing a failure is the signal the
contract test exists to surface.

The ``client`` fixture overrides only the database dependency; the grocery
service is left live, so these tests run the real four-path resolution,
``pd.read_parquet`` call, schema coercion, and response shaping.
"""
import hashlib
from contextlib import ExitStack, contextmanager
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

import pandas as pd
import pytest

from app.core.config import GROCERY_FILES, settings
from app.services import grocery as svc


@pytest.fixture(autouse=True)
def _isolate_grocery_caches():
    """Clear the parquet read caches around every contract test. The
    fixture/live mode-flip test relies on the cache being keyed by
    resolved path so a path change forces a fresh read; the other tests
    are insensitive to cache state but get isolation for free."""
    svc._clear_grocery_caches()
    yield
    svc._clear_grocery_caches()

# Values below are read directly off the canonical parquets in app/fixtures/.
KNOWN_STORE_ID = 1
KNOWN_DATE = "2024-07-01"
KNOWN_TOTAL_SALES = 87629.16
KNOWN_TRANSACTION_COUNT = 2307
DEPARTMENTS_PER_STORE = 10

# Maps each live-path setting to its canonical filename.
CANONICAL_FILES = {spec.setting: spec.filename for spec in GROCERY_FILES.values()}

# SHA-256 of each bundled fixture, as reported by the ETL for its
# data/processed/canonical/ output at commit 2be6147 (the reference-8
# chain, two-year window 2024-01-01 to 2025-12-31). They are computed on
# the ETL side and pinned here, so the test compares against an
# independent value rather than a re-hash of the same bytes. The store
# dimension carries street names without house numbers, and the flags
# come from bounded detection (same flags and severities, values within
# 1e-13 relative of the earlier files).
EXPECTED_FIXTURE_SHA256 = {
    "store_daily_metrics.parquet":
        "3b0f6c16796ed3b66f6922b3982c73be8a1a7744a60e36cef8626630daf4e41e",
    "department_daily_metrics.parquet":
        "9548c3d3f7cc17774bcf046a6d633b434492e03fd098859e7a37d5c5093b69a5",
    "dim_stores.parquet":
        "07bde6158cf47e093dbf72ecd627133af73ae83046d93c66b6188584fb34319b",
    "anomaly_flags.parquet":
        "793c9c11c06f0225041bd2861a0a2ff1ab03a55f931ae6ad78520c21b6a16d21",
    "detection_quality.json":
        "3e8de873aff3b1f7ee020b315195c5cd1ccf4c9f8afd495feefe9d347fc364f3",
}

# Extensions Git's autocrlf treats as text and normalizes to LF in the
# index. The committed bytes for these match what CI sees on Linux
# checkout; the working-tree bytes on Windows may carry CRLF. Pin the
# normalized form here so the test is platform-independent.
TEXT_EXTENSIONS = {".json"}


def _sha256_normalized(path: Path) -> str:
    """SHA-256 of file bytes after LF-normalization for text artifacts.

    Git's autocrlf normalizes text files in the index (LF in storage,
    CRLF restored on Windows checkout). To match what CI sees, the
    hash of a text fixture must be computed against its LF form
    regardless of which platform the test runs on. Binary artifacts
    (.parquet) bypass autocrlf entirely, so they're hashed raw - the
    bytes on disk equal the bytes in the index.

    A file is treated as text iff its suffix is in TEXT_EXTENSIONS.
    """
    raw = path.read_bytes()
    if path.suffix in TEXT_EXTENSIONS:
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _patched_settings(overrides):
    """Temporarily set the given attributes on the shared settings object."""
    with ExitStack() as stack:
        for name, value in overrides.items():
            stack.enter_context(patch.object(settings, name, value))
        yield


@pytest.mark.parametrize(
    "filename,expected_sha256",
    sorted(EXPECTED_FIXTURE_SHA256.items()),
)
def test_bundled_fixture_matches_canonical_sha256(filename, expected_sha256):
    """Each bundled fixture's SHA-256 matches the ETL canonical reference.

    The assertion compares a freshly computed SHA-256
    of the bundled file against a hash captured independently at the ETL
    boundary, not against a re-hash of the same bytes. Drift in any
    direction, a stale fixture, a corrupted copy, an inadvertent
    re-encode, fails the test with the offending filename in the
    parametrize ID.

    Text fixtures (.json) are hashed after LF-normalization so the test
    passes identically on Windows (working tree may carry CRLF) and
    Linux/CI (LF on checkout); see ``_sha256_normalized``. Binary
    fixtures (.parquet) are hashed raw - autocrlf doesn't touch them.
    """
    fixtures_dir = Path(settings.GROCERY_FIXTURES_DIR)
    fixture_path = fixtures_dir / filename
    assert fixture_path.is_file(), f"Fixture missing: {fixture_path}"
    actual_sha256 = _sha256_normalized(fixture_path)
    assert actual_sha256 == expected_sha256, (
        f"{filename} drifted from ETL canonical. "
        f"Expected {expected_sha256}, got {actual_sha256}."
    )


def test_store_1_2025_revenue_matches_canary():
    """Pins Store 1's 2025 revenue at the documented canary value.

    The portal's /about/architecture page cites
    Store 1's 2025 revenue (the value to the cent is $37,275,001.50 on
    the two-year canonical). This test pins that claim mechanically so
    the prose can't drift from the data, a canonical regeneration that
    moves the value fails CI here, prompting a documentation update
    (or an investigation into why the value changed).

    The platform-wide 2025 revenue is already CI-enforced via the
    byte-identity contract on store_daily_metrics.parquet; this test
    extends that enforcement to a per-store aggregate that the about
    page calls out specifically.

    The fixture's ``date`` column holds ``datetime.date`` objects, so the
    2025 filter reads the year off each value rather than slicing a string
    or using a datetime accessor; ``total_sales`` is the canonical revenue
    column for the store-day grain.
    """
    # Pinned at /about/architecture (portal repo) and the platform README.
    # Update both if this assertion ever needs to change.
    fixture_path = Path(settings.GROCERY_FIXTURES_DIR) / "store_daily_metrics.parquet"
    df = pd.read_parquet(fixture_path)
    store_1_2025 = df[
        (df["store_id"] == 1) & (df["date"].map(lambda d: d.year) == 2025)
    ]
    actual = round(store_1_2025["total_sales"].sum(), 2)
    expected = 37_275_001.50
    assert actual == expected, (
        f"Store 1 2025 revenue drifted from documented canary. "
        f"Expected ${expected:,.2f}, got ${actual:,.2f}. "
        f"Update /about/architecture page or investigate the drift."
    )


def test_api_serves_canonical_store_day_values(client):
    """/store-metrics returns the exact canonical row for a known store-day."""
    resp = client.get(
        "/store-metrics",
        params={
            "start_date": KNOWN_DATE,
            "end_date": KNOWN_DATE,
            "store_id": KNOWN_STORE_ID,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    items = body["items"]
    assert len(items) == 1
    item = items[0]
    assert item["date"] == KNOWN_DATE
    assert item["store_id"] == KNOWN_STORE_ID
    assert item["total_sales"] == KNOWN_TOTAL_SALES
    assert item["transaction_count"] == KNOWN_TRANSACTION_COUNT


def test_api_cross_grain_reconciliation(client):
    """Department net_sales for a store-day sum to the store-day total_sales.

    The ETL's own contract test asserts this invariant on its transform
    output; the same invariant must survive the API's read/serve pipeline.
    The two endpoints read different canonical parquets at different grains,
    so agreement is a genuine cross-grain check, not a tautology.
    """
    dept = client.get(
        "/department-metrics",
        params={
            "start_date": KNOWN_DATE,
            "end_date": KNOWN_DATE,
            "store_id": KNOWN_STORE_ID,
            "limit": 200,
        },
    ).json()
    # KNOWN_DATE is a store-day with all ten departments and no injected
    # duplicate, so a plain sum is the right comparison. Days with
    # duplicated rows are covered in test_department_duplicates.py.
    assert dept["total"] == DEPARTMENTS_PER_STORE
    dept_sum = round(sum(d["net_sales"] for d in dept["items"]), 2)

    store = client.get(
        "/store-metrics",
        params={
            "start_date": KNOWN_DATE,
            "end_date": KNOWN_DATE,
            "store_id": KNOWN_STORE_ID,
        },
    ).json()["items"][0]

    assert dept_sum == store["total_sales"] == KNOWN_TOTAL_SALES


def test_api_dim_stores_enforces_string_identifier_schema(client):
    """dim-stores serves zip and county_fips as zero-padded strings.

    The parquet stores both columns as int64; the service coerces them to
    5-character strings so identifiers with leading zeros round-trip and
    consumers treat them as identifiers, not numbers. This exercises that
    coercion against the real parquet, the route tests mock the service
    and so never run it.
    """
    rows = client.get("/dim-stores").json()
    assert len(rows) == 8
    by_id = {r["store_id"]: r for r in rows}

    store1 = by_id[1]
    assert store1["store_name"] == "Knot Shore - Kirkwood"
    assert all(r["store_name"].isascii() for r in rows)
    assert isinstance(store1["zip"], str)
    assert store1["zip"] == "63122"
    assert isinstance(store1["county_fips"], str)
    assert store1["county_fips"] == "29189"
    # open_date is coerced from the parquet's string storage to a typed
    # date and serialized back as an ISO string.
    assert store1["open_date"] == "2009-04-15"

    # Every store's identifier strings are exactly five characters.
    for row in rows:
        assert isinstance(row["zip"], str) and len(row["zip"]) == 5
        assert isinstance(row["county_fips"], str) and len(row["county_fips"]) == 5


def test_fixture_and_live_modes_serve_identical_output(client, tmp_path):
    """Fixture and live modes return identical responses for identical input.

    Fixture mode serves the bundled app/fixtures files. Live mode is
    simulated by copying the same files to a separate location and
    pointing the five ``*_PATH`` settings at the copies. Same bytes
    underneath, so every endpoint must serve identical responses and
    /health must report the mode it is actually operating in.
    """
    fixtures_dir = Path(settings.GROCERY_FIXTURES_DIR)
    requests = [
        ("/store-metrics", {"limit": 50}),
        ("/department-metrics", {"limit": 50}),
        ("/anomalies", {"limit": 50}),
        ("/dim-stores", {}),
        ("/dashboard-summary", {"start_date": "2024-07-01", "end_date": "2025-12-31"}),
        ("/insights/detection-quality", {}),
    ]

    # Fixture mode: no *_PATH set, bundled fixtures served.
    assert settings.grocery_data_source == "fixture"
    assert client.get("/health").json()["grocery_pipeline"]["mode"] == "fixture"
    fixture = {path: client.get(path, params=p).json() for path, p in requests}

    # Live mode: copy the canonical files out and resolve to the copies.
    overrides = {}
    for setting_name, filename in CANONICAL_FILES.items():
        dest = tmp_path / filename
        copyfile(fixtures_dir / filename, dest)
        overrides[setting_name] = str(dest)

    with _patched_settings(overrides):
        assert settings.grocery_data_source == "live"
        assert client.get("/health").json()["grocery_pipeline"]["mode"] == "live"
        live = {path: client.get(path, params=p).json() for path, p in requests}

    assert live == fixture
