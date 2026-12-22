"""Session tokens for the triage tests, signed with a key made per run.

``mint`` builds a token the way Clerk does (RS256, a key id, iss, sub,
azp, iat, nbf, exp); keyword arguments override or remove claims and the
header, so each check in app/core/auth.py can be failed on its own.
"""

from __future__ import annotations

import time
from functools import cache
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://clerk.knotshore.test"
PORTAL = "https://knotshore.test"
KID = "ins_test_key"
_DROP = object()


@cache
def private_key(name: str = "main") -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_pem(name: str = "main") -> str:
    return private_key(name).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def mint(
    sub: str = "user_analyst", *, key: str = "main", algorithm: str = "RS256",
    kid: Any = KID, **claims: Any,
) -> str:
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": ISSUER, "sub": sub, "azp": PORTAL, "sid": "sess_test",
        "iat": now, "nbf": now - 5, "exp": now + 60,
    }
    for name, value in {"sub": sub, **claims}.items():
        if value is _DROP:
            body.pop(name, None)
        else:
            body[name] = value
    headers = {} if kid is _DROP else {"kid": kid}
    if algorithm == "HS256":
        return jwt.encode(body, "a shared secret of at least 32 bytes!!", algorithm="HS256",
                          headers=headers)
    return jwt.encode(body, private_key(key), algorithm=algorithm, headers=headers)


def drop() -> Any:
    """Use as a claim value to leave the claim out."""
    return _DROP
