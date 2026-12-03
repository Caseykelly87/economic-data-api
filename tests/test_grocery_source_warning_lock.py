"""The one-time "DATABASE_URL is invalid" warning is guarded by the module lock.

Request threads call _warn_invalid_url concurrently. The flag it checks and
sets must be read and written under grocery_source's lock, and the warning
must come out exactly once however many threads race for it.
"""
import threading

import pytest

from app.services import grocery_source


class _SpyLock:
    """A real lock that counts how often it is entered."""

    def __init__(self) -> None:
        self._inner = threading.Lock()
        self.entries = 0

    def __enter__(self) -> "_SpyLock":
        self._inner.acquire()
        self.entries += 1
        return self

    def __exit__(self, *exc: object) -> None:
        self._inner.release()


class _WarningRecorder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def warning(self, event: str, **_fields: object) -> None:
        self.calls.append(event)


@pytest.fixture(autouse=True)
def _fresh_flag():
    grocery_source.reset()
    yield
    grocery_source.reset()


def test_flag_is_read_and_set_under_the_lock(monkeypatch):
    spy = _SpyLock()
    monkeypatch.setattr(grocery_source, "_lock", spy)
    monkeypatch.setattr(grocery_source, "logger", _WarningRecorder())

    grocery_source._warn_invalid_url("DATABASE_URL has an unsupported scheme")

    assert spy.entries >= 1


def test_concurrent_callers_log_the_warning_once(monkeypatch):
    recorder = _WarningRecorder()
    monkeypatch.setattr(grocery_source, "logger", recorder)
    threads = 32
    barrier = threading.Barrier(threads)

    def call() -> None:
        barrier.wait()
        grocery_source._warn_invalid_url("DATABASE_URL has an unsupported scheme")

    workers = [threading.Thread(target=call) for _ in range(threads)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()

    assert recorder.calls == ["database_url_invalid"]
