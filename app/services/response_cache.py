"""In-process cache for the page summaries.

Entries are keyed on the endpoint, its arguments and the data token of
the request's source: the latest pipeline run (id, status, finish time)
and data-through date in database mode, the files' identity in file
mode. A new or finished run changes the token, so the next request
builds a fresh entry and the old one ages out of the LRU. Each process
(each Cloud Run instance) has its own cache.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")

# One data token needs about 22 entries today (three index summaries, one
# per store and per department, the exceptions set); entries for older
# tokens age out. Filtered exception requests are never cached.
MAX_ENTRIES = 32

_lock = threading.Lock()
_entries: OrderedDict[Hashable, object] = OrderedDict()
_stats = {"hits": 0, "misses": 0}


def get_or_build(key: Hashable, build: Callable[[], T]) -> T:
    with _lock:
        if key in _entries:
            _entries.move_to_end(key)
            _stats["hits"] += 1
            return _entries[key]  # type: ignore[return-value]
        _stats["misses"] += 1
    value = build()
    with _lock:
        _entries[key] = value
        _entries.move_to_end(key)
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)
    return value


def clear() -> None:
    with _lock:
        _entries.clear()
        _stats["hits"] = 0
        _stats["misses"] = 0


def stats() -> dict[str, int]:
    with _lock:
        return {**_stats, "entries": len(_entries)}
