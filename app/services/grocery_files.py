"""File side of the grocery data: the parquet files and the detection
report, each from its live path (``*_PATH`` setting) or the bundled copy.

Each loader resolves its path through settings, then reads through a
one-entry lru_cache keyed on the path plus the file's modification time
and size. A new path, or a new file written at the same path, changes
the key, so the next request reads the new contents without a restart
and the old frame is evicted. A frame read while the file was being
replaced is not kept. Cached frames are shared across requests
and must not be mutated in place. Log lines name the data set, never
its location.
"""
import json
import os
from functools import lru_cache
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import structlog

from app.core.config import GROCERY_FILES, settings
from app.core.errors import ServiceUnavailableError

logger = structlog.get_logger(__name__)

def _file_key(path: str) -> tuple[str, int, int]:
    """(path, mtime_ns, size) for the cache key."""
    stat = os.stat(path)
    return path, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=1)
def _load_store_metrics_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_anomaly_flags_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_department_metrics_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@lru_cache(maxsize=1)
def _load_dim_stores_df_cached(path: str, mtime_ns: int, size: int) -> pd.DataFrame:
    return pd.read_parquet(path)


def _clear_grocery_caches() -> None:
    """Clear the four parquet read caches and the detection-quality JSON
    cache, so the next read hits disk."""
    _load_store_metrics_df_cached.cache_clear()
    _load_anomaly_flags_df_cached.cache_clear()
    _load_department_metrics_df_cached.cache_clear()
    _load_dim_stores_df_cached.cache_clear()
    # Imported here because services.insights imports nothing from this
    # module and only tests need the combined clear.
    from app.services.insights import _clear_detection_quality_cache
    _clear_detection_quality_cache()


def require_file(name: str) -> str:
    """Resolved path of grocery file ``name``. Raises
    ServiceUnavailableError (HTTP 503) when it does not exist; the message
    names the file but not its location."""
    path, _source = settings.grocery_file(name)
    if not Path(path).is_file():
        logger.error("grocery_file_missing", file=name)
        raise ServiceUnavailableError(f"Grocery data file {name} is not available.")
    return path


def _load(name: str, cached_reader) -> pd.DataFrame:
    """Read through the cache, keyed on the file as it was before the
    read. If the file changed by the time the read ended, the frame may
    not be the one that key names, so it is returned for this call but
    not kept."""
    path = require_file(name)
    key = _file_key(path)
    frame = cached_reader(*key)
    try:
        unchanged = _file_key(path) == key
    except OSError:
        unchanged = False
    if not unchanged:
        cached_reader.cache_clear()
    return frame


def load_store_metrics_df() -> pd.DataFrame:
    """Read the resolved store_daily_metrics parquet into a DataFrame."""
    return _load("store_daily_metrics", _load_store_metrics_df_cached)


def load_anomaly_flags_df() -> pd.DataFrame:
    """Read the resolved anomaly_flags parquet into a DataFrame."""
    return _load("anomaly_flags", _load_anomaly_flags_df_cached)


def load_department_metrics_df() -> pd.DataFrame:
    """Read the resolved department_daily_metrics parquet into a DataFrame."""
    return _load("department_daily_metrics", _load_department_metrics_df_cached)


def load_dim_stores_df() -> pd.DataFrame:
    """Read the resolved dim_stores parquet into a DataFrame."""
    return _load("dim_stores", _load_dim_stores_df_cached)


def _is_readable(name: str, path: str) -> bool:
    """Cheap readability probe: parse the parquet footer without loading
    row data, or parse the detection-quality JSON and validate it against
    the model /insights/detection-quality serves."""
    try:
        if path.endswith(".parquet"):
            pq.read_metadata(path)
        else:
            # Imported here: services.insights imports this module.
            from app.services.insights import build_detection_quality

            build_detection_quality(json.loads(Path(path).read_text(encoding="utf-8")))
    except Exception as exc:
        # The exception text can contain the path, so only its type is logged.
        logger.warning("grocery_file_unreadable", file=name, error_type=type(exc).__name__)
        return False
    return True


def probe_files() -> dict[str, dict[str, object]]:
    """For /health: each grocery file's actual source and whether it can
    be read. Paths are deliberately left out of the result."""
    report: dict[str, dict[str, object]] = {}
    for name in GROCERY_FILES:
        path, source = settings.grocery_file(name)
        readable = Path(path).is_file() and _is_readable(name, path)
        report[name] = {"source": source, "readable": readable}
    return report


def files_token() -> tuple[tuple[str, int, int] | None, ...]:
    """Identity of the four parquet files currently resolved (path,
    mtime, size; None for a missing file). Used as the data token for
    cached responses in file mode."""
    token: list[tuple[str, int, int] | None] = []
    for name in ("store_daily_metrics", "department_daily_metrics", "anomaly_flags", "dim_stores"):
        path, _source = settings.grocery_file(name)
        token.append(_file_key(path) if Path(path).is_file() else None)
    return tuple(token)
