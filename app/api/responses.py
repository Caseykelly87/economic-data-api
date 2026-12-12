"""Response declarations shared by the grocery routes, for the OpenAPI
document."""
from typing import Any

from app.schemas.grocery import ServiceUnavailableOut

NOT_SERVING: dict[int | str, dict[str, Any]] = {
    503: {
        "model": ServiceUnavailableOut,
        "description": "A database is configured but not serving (unreachable, answering "
        "with an error, empty, or busy) and the request reaches past the last date of the "
        "bundled files; or the database is busy. Sent with Retry-After.",
    }
}
