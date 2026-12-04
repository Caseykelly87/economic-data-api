"""In-process cache for the page summaries.

Entries are keyed on the endpoint, its arguments and the data token of
the request's source: the latest pipeline run (id, status, finish time)
and data-through date in database mode, the files' identity in file
mode. A new or finished run changes the token, so the next request
builds a fresh entry and the old one ages out of the LRU. An entry may
also carry a time to live (the summaries' landing fallback does). Each
process (each Cloud Run instance) has its own cache.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")

# One data token needs about 22 entries today (three index summaries, one
# per store and per department, the exceptions set); entries for older
# tokens age out. Filtered exception requests are never cached.
MAX_ENTRIES = 32

_lock = threading.Lock()
_entries: OrderedDict[Hashable, tuple[object, float | None]] = OrderedDict()
_stats = {"hits": 0, "misses": 0}

# Monotonic seconds; tests replace it to move time.
clock: Callable[[], float] = time.monotonic


def get(key: Hashable) -> object | None:
    """The cached value, or None when absent or expired (counted as a hit
    only when found)."""
    with _lock:
        entry = _entries.get(key)
        if entry is None:
            return None
        value, expires = entry
        if expires is not None and clock() >= expires:
            del _entries[key]
            return None
        _entries.move_to_end(key)
        _stats["hits"] += 1
        return value


def put(key: Hashable, value: object, ttl: float | None = None) -> None:
    """Store a value just built (counted as a miss), for ``ttl`` seconds
    or until it ages out of the LRU."""
    with _lock:
        _stats["misses"] += 1
        _entries[key] = (value, None if ttl is None else clock() + ttl)
        _entries.move_to_end(key)
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)


def get_or_build(key: Hashable, build: Callable[[], T], ttl: float | None = None) -> T:
    found = get(key)
    if found is not None:
        return found  # type: ignore[return-value]
    value = build()
    put(key, value, ttl)
    return value


def clear() -> None:
    with _lock:
        _entries.clear()
        _stats["hits"] = 0
        _stats["misses"] = 0


def stats() -> dict[str, int]:
    with _lock:
        return {**_stats, "entries": len(_entries)}
