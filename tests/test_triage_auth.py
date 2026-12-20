"""Session token checks and the switch for the triage routes.

The database is never reached here: routes that would need it run with
the transaction and the workspace lookup replaced. tests/integration/
test_triage_postgres.py runs the same routes against a real database.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import jwt
import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import DBAPIError

from app.api.routes import triage as routes
from app.core import auth
from app.core.config import settings
from app.db import triage_session
from app.main import app
from app.services import triage as svc
from tests import triage_tokens as tokens

ROUTES = [
    ("GET", "/triage/me"),
    ("GET", "/triage/exceptions"),
    ("GET", "/triage/exceptions/2025-12-31/6/avg_ticket_band"),
    ("POST", "/triage/exceptions/2025-12-31/6/avg_ticket_band/acknowledge"),
    ("PUT", "/triage/exceptions/2025-12-31/6/avg_ticket_band/status"),
    ("POST", "/triage/exceptions/2025-12-31/6/avg_ticket_band/notes"),
    ("GET", "/triage/orphans"),
    ("POST", "/triage/demo"),
]


class FakeJwks:
    """Stands in for PyJWKClient: knows the keys it is given, or fails."""

    def __init__(self, keys: dict[str, str] | None = None, *, down: bool = False) -> None:
        self.keys = keys or {}
        self.down = down
        self.calls = 0

    def get_signing_key(self, kid: str):
        self.calls += 1
        if self.down:
            raise jwt.PyJWKClientConnectionError("unreachable")
        if kid not in self.keys:
            raise jwt.PyJWKClientError("no such key")
        return SimpleNamespace(key=tokens.private_key(self.keys[kid]).public_key())


@pytest.fixture
def triage_on(monkeypatch) -> FakeJwks:
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", True)
    monkeypatch.setattr(settings, "CLERK_ISSUER", tokens.ISSUER)
    monkeypatch.setattr(settings, "CLERK_AUTHORIZED_PARTIES", tokens.PORTAL)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", tokens.public_pem())
    monkeypatch.setattr(
        settings, "TRIAGE_DATABASE_URL", SecretStr("postgresql://ks_app:pw@127.0.0.1:9/none_test"),
    )
    jwks = FakeJwks()
    monkeypatch.setattr(auth, "_jwks_client", lambda issuer: jwks)
    monkeypatch.setattr(auth, "_jwks_down_until", 0.0)
    return jwks


@pytest.fixture
def no_database(monkeypatch) -> list:
    """Routes run with a stand-in transaction and no workspace."""
    opened: list = []

    @contextmanager
    def fake_transaction(principal, request_id) -> Iterator[object]:
        opened.append((principal, request_id))
        yield object()

    monkeypatch.setattr(routes, "triage_transaction", fake_transaction)
    monkeypatch.setattr(svc, "workspaces", lambda conn: [])
    return opened


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _call(client: TestClient, method: str, path: str, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = {"status": "investigating", "version": 0} if path.endswith("/status") else (
        {"body": "x"} if path.endswith("/notes") else None)
    return client.request(method, path, headers=headers, json=body)


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_triage_route_is_404_while_triage_is_off(client, method, path, monkeypatch):
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", False)
    resp = _call(client, method, path, tokens.mint())
    assert resp.status_code == 404


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_triage_route_needs_a_token(client, triage_on, method, path):
    resp = _call(client, method, path)
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer not-a-jwt", "token"])
def test_a_malformed_authorization_header_is_401(client, triage_on, header):
    resp = client.get("/triage/me", headers={"Authorization": header})
    assert resp.status_code == 401


def test_a_good_token_reaches_the_route_as_its_user(client, triage_on, no_database):
    resp = client.get("/triage/me", headers={"Authorization": f"Bearer {tokens.mint()}"})
    assert resp.status_code == 200
    assert resp.json() == {"user_id": "user_analyst", "workspaces": []}
    principal, request_id = no_database[0]
    assert principal.user_id == "user_analyst"
    assert request_id == resp.headers["X-Request-ID"]


def test_a_member_of_no_workspace_gets_no_workspace(client, triage_on, no_database):
    resp = client.get("/triage/exceptions", headers={"Authorization": f"Bearer {tokens.mint()}"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "no_workspace"


def _reason(token: str) -> str:
    with pytest.raises(auth.InvalidToken) as err:
        auth.verify_token(token)
    return err.value.reason


@pytest.mark.parametrize("claims,reason", [
    ({"exp": -60}, "expired"),
    ({"nbf": 60}, "not_yet_valid"),
    ({"iss": "https://clerk.someone-else.test"}, "issuer"),
    ({"azp": "https://knot-shore-portal.vercel.app"}, "authorized_party"),
    ({"azp": tokens.drop()}, "authorized_party"),
    ({"sub": tokens.drop()}, "missing_claim"),
    ({"exp": tokens.drop()}, "missing_claim"),
    ({"nbf": tokens.drop()}, "missing_claim"),
    ({"sub": "user_1; drop table"}, "subject"),
    ({"sub": "x" * 65}, "subject"),
    ({"sub": "user_analyst\n"}, "subject"),
])
def test_tokens_that_fail_a_claim_check(triage_on, claims, reason):
    # exp and nbf are given as seconds from now, taken when the test runs.
    now = int(time.time())
    claims = {k: now + v if k in ("exp", "nbf") and isinstance(v, int) else v
              for k, v in claims.items()}
    assert _reason(tokens.mint(**claims)) == reason


def test_only_rs256_with_a_key_id_is_accepted(triage_on):
    assert _reason(tokens.mint(algorithm="HS256")) == "algorithm"
    assert _reason(tokens.mint(algorithm="RS512")) == "algorithm"
    assert _reason(tokens.mint(kid=tokens.drop())) == "missing_key_id"
    assert _reason("abc.def.ghi") == "malformed"


def test_a_few_seconds_of_clock_skew_are_allowed(triage_on):
    now = int(time.time())
    assert auth.verify_token(tokens.mint(exp=now - 3)).user_id == "user_analyst"
    assert auth.verify_token(tokens.mint(nbf=now + 3)).user_id == "user_analyst"


def test_the_pem_key_verifies_without_a_network_call(triage_on):
    auth.verify_token(tokens.mint())
    assert triage_on.calls == 0


def test_a_rotated_key_is_read_from_the_jwks(triage_on):
    triage_on.keys = {"ins_new_key": "rotated"}
    principal = auth.verify_token(tokens.mint(key="rotated", kid="ins_new_key"))
    assert principal.user_id == "user_analyst"
    assert triage_on.calls == 1


def test_an_unknown_key_id_is_401(triage_on):
    assert _reason(tokens.mint(key="rotated", kid="ins_unknown")) == "unknown_key_id"


def test_without_a_pem_key_the_jwks_is_used(triage_on, monkeypatch):
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", None)
    triage_on.keys = {tokens.KID: "main"}
    assert auth.verify_token(tokens.mint()).user_id == "user_analyst"


def test_a_jwks_outage_with_no_usable_pem_key_is_503(client, triage_on, monkeypatch):
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", None)
    triage_on.down = True
    resp = client.get("/triage/me", headers={"Authorization": f"Bearer {tokens.mint()}"})
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "30"


def test_a_pem_key_pasted_on_one_line_is_accepted(triage_on, monkeypatch):
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", tokens.public_pem().replace("\n", "\\n"))
    assert auth.verify_token(tokens.mint()).user_id == "user_analyst"


def test_triage_without_its_settings_is_503(client, triage_on, monkeypatch):
    monkeypatch.setattr(settings, "CLERK_ISSUER", None)
    resp = client.get("/triage/me", headers={"Authorization": f"Bearer {tokens.mint()}"})
    assert resp.status_code == 503
    monkeypatch.setattr(settings, "CLERK_ISSUER", tokens.ISSUER)
    monkeypatch.setattr(settings, "TRIAGE_DATABASE_URL", None)
    triage_session.get_triage_engine.cache_clear()
    resp = client.get("/triage/me", headers={"Authorization": f"Bearer {tokens.mint()}"})
    assert resp.status_code == 503
    assert "TRIAGE_DATABASE_URL" in resp.json()["detail"]
    triage_session.get_triage_engine.cache_clear()


def test_no_token_reaches_a_log_line_or_a_response(client, triage_on, no_database):
    good, bad = tokens.mint(), tokens.mint(iss="https://elsewhere.test")
    with structlog.testing.capture_logs() as logs:
        responses = [
            client.get("/triage/me", headers={"Authorization": f"Bearer {t}"}) for t in (good, bad)
        ]
    text = repr(logs) + "".join(r.text for r in responses)
    for token in (good, bad):
        assert token not in text
        assert token.split(".")[1] not in text
    assert any(e.get("reason") == "issuer" for e in logs)


class _Orig(Exception):
    def __init__(self, pgcode: str) -> None:
        super().__init__("raw database text that must not be shown")
        self.pgcode = pgcode


@pytest.mark.parametrize("pgcode,status,code", [
    ("42501", 403, "forbidden"),
    ("KS001", 409, "limit_reached"),
    ("KS002", 429, "demo_full"),
    ("KS003", 404, "not_found"),
    ("KS004", 409, "already_member"),
    ("22023", 422, "invalid"),
    ("23505", 409, "stale"),
    ("57014", 503, "busy"),
])
def test_database_refusals_become_clear_answers(pgcode, status, code):
    with pytest.raises(svc.TriageError) as err, svc.translate():
        raise DBAPIError("statement", {}, _Orig(pgcode))
    assert (err.value.status, err.value.code) == (status, code)
    assert "raw database text" not in err.value.detail


def test_other_database_errors_are_left_to_the_503_handler():
    with pytest.raises(DBAPIError), svc.translate():
        raise DBAPIError("statement", {}, _Orig("08006"))


def test_cross_origin_writes_stay_refused(client, triage_on):
    """The triage routes are called by the portal's server; browsers on
    other origins still get a GET-only, credential-free CORS policy."""
    resp = client.options("/triage/demo", headers={
        "Origin": "https://example.test", "Access-Control-Request-Method": "POST",
    })
    assert "POST" not in resp.headers.get("access-control-allow-methods", "")
    assert resp.headers.get("access-control-allow-credentials") != "true"


def test_after_a_jwks_outage_requests_fail_fast_until_the_retry_time(triage_on, monkeypatch):
    """The fetch holds the client's lock, so after one failure the next
    requests answer 503 at once instead of queuing for another try."""
    triage_on.down = True
    for _ in range(3):
        with pytest.raises(auth.KeysUnavailable):
            auth._jwks_key(tokens.ISSUER, tokens.KID)
    assert triage_on.calls == 1
    assert auth.JWKS_TIMEOUT_SECONDS <= 2
    monkeypatch.setattr(auth, "_jwks_down_until", 0.0)
    triage_on.down = False
    triage_on.keys = {tokens.KID: "main"}
    assert auth._jwks_key(tokens.ISSUER, tokens.KID) is not None
    assert triage_on.calls == 2


@pytest.mark.parametrize("on", [False, True])
def test_triage_answers_are_never_stored(client, monkeypatch, on):
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", on)
    resp = client.get("/triage/me")
    assert resp.status_code == (401 if on else 404)
    assert resp.headers["Cache-Control"] == "no-store"
    assert client.get("/health").headers.get("Cache-Control") != "no-store"


def test_demo_capacity_needs_no_token_and_is_404_while_off(client, triage_on, monkeypatch):
    from app.services import response_cache

    opened: list = []

    @contextmanager
    def fake_transaction(principal, request_id) -> Iterator[object]:
        opened.append(principal)
        yield object()

    monkeypatch.setattr(routes, "triage_transaction", fake_transaction)
    monkeypatch.setattr(svc, "demo_capacity", lambda conn: {"available": True, "seats_left": 7})
    response_cache.clear()
    resp = client.get("/triage/demo/capacity")
    assert resp.status_code == 200
    assert resp.json() == {"available": True, "seats_left": 7}
    assert resp.headers["Cache-Control"] == "no-store"
    assert opened == [None]
    monkeypatch.setattr(settings, "TRIAGE_ENABLED", False)
    assert client.get("/triage/demo/capacity").status_code == 404
    response_cache.clear()
