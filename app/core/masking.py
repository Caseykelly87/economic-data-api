"""Mask connection details and file paths in text bound for the logs.

The database paths log only an exception's type, because a driver's
message names the host. An unexpected error can carry the same details
from anywhere, so the unhandled-error log runs its message through
mask_message first: URLs, credentials, key=value connection settings,
IPv4 addresses, absolute paths and dotted host names are replaced by a
placeholder. The stack is logged separately, without the message.
"""
from __future__ import annotations

import re

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # scheme://anything, credentials and query included
    (re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"]+"), "<url>"),
    # user:password@host without a scheme
    (re.compile(r"[^\s'\"@:/]+:[^\s'\"@]+@[^\s'\"]+"), "<credentials>"),
    # libpq-style settings: host=..., password=...
    (
        re.compile(r"\b(host|hostaddr|password|user|dbname|port)=[^\s'\"]+", re.IGNORECASE),
        r"\1=<masked>",
    ),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<host>"),
    (re.compile(r"(?<![\w.:/<-])/[^\s'\"]+"), "<path>"),
    (re.compile(r"\b(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}\b"), "<host>"),
)


def mask_message(text: str) -> str:
    """``text`` with URLs, credentials, connection settings, addresses,
    absolute paths and dotted host names replaced by placeholders."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
