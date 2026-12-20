"""Session token checks for the triage routes.

The portal's server sends the user's Clerk session token as
``Authorization: Bearer <token>``. A token is accepted only when it is
RS256, carries a key id, is signed by the instance's key, is inside its
``exp`` and ``nbf`` (with a few seconds of clock skew), was issued by
``CLERK_ISSUER`` and was minted for one of ``CLERK_AUTHORIZED_PARTIES``
(its ``azp``). Its ``sub`` is the user id the database policies use.

The key comes from ``CLERK_JWT_KEY`` (PEM) without a network call. When
that key does not verify the token's signature (Clerk has rotated its
key), or no PEM is set, the key with the token's id is read from the
issuer's JWKS. An unknown key id is a 401; a JWKS that cannot be reached
is a 503. The token itself is never logged or echoed.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
import structlog
from fastapi import Depends, HTTPException, Request
from jwt import PyJWKClient

from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError

logger = structlog.get_logger(__name__)

ALGORITHM = "RS256"
# The database holds user ids to this shape (triage.members_user_id_check).
# fullmatch, not match: "$" also matches before a final newline.
_USER_ID = re.compile(r"[A-Za-z0-9_]{1,64}")
_BEARER = re.compile(r"Bearer ([A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)")
_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


@dataclass(frozen=True)
class Principal:
    """The signed-in user a request acts for."""

    user_id: str


class InvalidToken(Exception):
    """The token is not acceptable. ``reason`` is safe to log: it names the
    check that failed, never the token or its claims."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class KeysUnavailable(Exception):
    """The issuer's JWKS could not be read."""


# The JWKS is read only when the PEM key does not verify a token (a key
# rotation) or no PEM is set. The client holds a lock while it fetches,
# and FastAPI runs this check in its shared thread pool, so an issuer
# that does not answer must not hold threads for long: the fetch gives
# up after JWKS_TIMEOUT_SECONDS, and after a failed fetch every request
# answers 503 at once for JWKS_RETRY_AFTER_SECONDS instead of queuing
# behind the lock for another try.
JWKS_TIMEOUT_SECONDS = 2
JWKS_RETRY_AFTER_SECONDS = 30
_jwks_down_until = 0.0
_jwks_down_lock = threading.Lock()


@lru_cache(maxsize=4)
def _jwks_client(issuer: str) -> PyJWKClient:
    return PyJWKClient(
        issuer.rstrip("/") + "/.well-known/jwks.json", cache_keys=True, lifespan=3600,
        timeout=JWKS_TIMEOUT_SECONDS,
    )


@lru_cache(maxsize=4)
def _pem_key(pem: str) -> Any:
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    # Cloud Run variables keep a PEM on one line when it is pasted with
    # literal "\n"; both forms are accepted.
    return load_pem_public_key(pem.replace("\\n", "\n").encode())


def _jwks_key(issuer: str, kid: str) -> Any:
    global _jwks_down_until
    if time.monotonic() < _jwks_down_until:
        raise KeysUnavailable()
    try:
        return _jwks_client(issuer).get_signing_key(kid).key
    except jwt.PyJWKClientConnectionError as exc:
        with _jwks_down_lock:
            _jwks_down_until = time.monotonic() + JWKS_RETRY_AFTER_SECONDS
        raise KeysUnavailable() from exc
    except jwt.PyJWKClientError as exc:
        raise InvalidToken("unknown_key_id") from exc


def verify_token(token: str) -> Principal:
    """Check a session token and return the user it names."""
    settings = get_settings()
    issuer = settings.CLERK_ISSUER
    parties = settings.clerk_authorized_parties
    if not issuer or not parties:
        raise ServiceUnavailableError("Triage sign-in is not configured.")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.DecodeError as exc:
        raise InvalidToken("malformed") from exc
    if header.get("alg") != ALGORITHM:
        raise InvalidToken("algorithm")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise InvalidToken("missing_key_id")

    def decode(key: Any) -> dict[str, Any]:
        return jwt.decode(
            token,
            key=key,
            algorithms=[ALGORITHM],
            issuer=issuer,
            leeway=settings.CLERK_CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "nbf", "iat", "iss", "sub"], "verify_aud": False},
        )

    try:
        claims: dict[str, Any] | None = None
        if settings.CLERK_JWT_KEY:
            try:
                claims = decode(_pem_key(settings.CLERK_JWT_KEY))
            except jwt.InvalidSignatureError:
                claims = None
        if claims is None:
            claims = decode(_jwks_key(issuer, kid))
    except jwt.ExpiredSignatureError as exc:
        raise InvalidToken("expired") from exc
    except jwt.ImmatureSignatureError as exc:
        raise InvalidToken("not_yet_valid") from exc
    except jwt.InvalidIssuerError as exc:
        raise InvalidToken("issuer") from exc
    except jwt.MissingRequiredClaimError as exc:
        raise InvalidToken("missing_claim") from exc
    except jwt.InvalidSignatureError as exc:
        raise InvalidToken("signature") from exc
    except jwt.InvalidTokenError as exc:
        raise InvalidToken("invalid") from exc

    if claims.get("azp") not in parties:
        raise InvalidToken("authorized_party")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not _USER_ID.fullmatch(sub):
        raise InvalidToken("subject")
    return Principal(user_id=sub)


def triage_enabled() -> None:
    """Dependency: every triage route answers 404 while triage is off."""
    if not get_settings().TRIAGE_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")


def require_user(request: Request, _: None = Depends(triage_enabled)) -> Principal:
    """Dependency: the signed-in user, or 401."""
    match = _BEARER.fullmatch(request.headers.get("Authorization", ""))
    if match is None:
        logger.info("triage_token_rejected", reason="missing")
        raise HTTPException(
            status_code=401, detail="Sign in to use triage.", headers=_UNAUTHORIZED_HEADERS,
        )
    try:
        return verify_token(match.group(1))
    except InvalidToken as exc:
        logger.info("triage_token_rejected", reason=exc.reason)
        raise HTTPException(
            status_code=401, detail="Sign in to use triage.", headers=_UNAUTHORIZED_HEADERS,
        ) from None
    except KeysUnavailable:
        logger.warning("triage_keys_unavailable")
        raise ServiceUnavailableError(
            "The sign-in keys cannot be read right now.", retry_after=30,
        ) from None
