"""In-process cache for the page summaries.

Entries are keyed on the endpoint, its arguments and the data token of
the request's source: the latest pipeline run (id, status, finish time)
and data-through date in database mode, the files' identity in file
mode. A new or finished run changes the token, so the next request
builds a fresh entry and the old one ages out of the LRU. An entry may
also carry a time to live (the summaries' landing fallback does). Each
process (each Cloud Run instance) has its own cache.

The capacity follows the data: one data token needs one entry per
summary page (the dashboard, the store and department indexes, the
default exceptions set, and one drilldown per store and per
department), and the summaries report that count through size_for.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")

# The smallest capacity, and the room above one token's pages for a
# landing answer beside a mart answer while a build finishes. Filtered
# exception requests are never cached.
MIN_ENTRIES = 32
HEADROOM = 8

_lock = threading.Lock()
_capacity = MIN_ENTRIES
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
        while len(_entries) > _capacity:
            _entries.popitem(last=False)


def get_or_build(key: Hashable, build: Callable[[], T], ttl: float | None = None) -> T:
    found = get(key)
    if found is not None:
        return found  # type: ignore[return-value]
    value = build()
    put(key, value, ttl)
    return value


def size_for(pages: int) -> None:
    """Hold ``pages`` entries plus HEADROOM, never fewer than MIN_ENTRIES.
    A smaller size evicts the oldest entries at the next put."""
    global _capacity
    with _lock:
        _capacity = max(MIN_ENTRIES, pages + HEADROOM)


def capacity() -> int:
    with _lock:
        return _capacity


def clear() -> None:
    global _capacity
    with _lock:
        _capacity = MIN_ENTRIES
        _entries.clear()
        _stats["hits"] = 0
        _stats["misses"] = 0


def stats() -> dict[str, int]:
    with _lock:
        return {**_stats, "entries": len(_entries)}
