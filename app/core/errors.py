"""Exceptions that map to a specific HTTP response."""


class ServiceUnavailableError(Exception):
    """A dependency the request needs is not available.

    Rendered as HTTP 503 with ``reason`` as the ``detail``. The reason is
    shown to clients, so it must not contain secrets or filesystem paths.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
