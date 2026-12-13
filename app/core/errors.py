"""Exceptions that map to a specific HTTP response."""


class ServiceUnavailableError(Exception):
    """A dependency the request needs is not available.

    Rendered as HTTP 503 with ``reason`` as the ``detail`` and ``body``
    merged into the JSON object. Both are shown to clients, so they must
    not contain secrets or filesystem paths.
    """

    def __init__(self, reason: str, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        # Seconds for the Retry-After header; None sends no header.
        self.retry_after = retry_after
        # Extra fields for the response body.
        self.body: dict[str, object] = {}
