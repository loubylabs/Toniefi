"""The identity proxy's token decides who a request belongs to, or it is refused."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from starlette.responses import JSONResponse

from app import auth, config, db, jobs, main, tenant
from tests.multi_user import HEADER, KID, ORIGIN, multi_user_app, new_key, public_jwk

SIGN_IN = {"detail": "Sign in required."}
CROSS_SITE = {"detail": "Cross-site request refused."}


@pytest.fixture
def mu(monkeypatch):
    return multi_user_app(monkeypatch)


@pytest.fixture
def spy(mu):
    """The middleware in front of an app that records every call it receives."""
    calls: list[str] = []

    async def app(scope, receive, send):
        calls.append(tenant.current().email)
        await JSONResponse({"user": tenant.current().email})(scope, receive, send)

    return TestClient(auth.IdentityMiddleware(app)), calls


def b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def hs256_signed_with_public_key(mu) -> str:
    """The classic confusion attack: HMAC keyed with the published RSA key."""
    secret = mu.key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    body = b64(json.dumps(mu.claims_for("ann@example.com")).encode())
    signature = b64(hmac.new(secret, head + b"." + body, hashlib.sha256).digest())
    return (head + b"." + body + b"." + signature).decode()


def without_claim(name: str):
    def token(mu) -> str:
        claims = mu.claims_for("ann@example.com")
        del claims[name]
        return mu.sign(claims)
    return token


REJECTED_TOKENS = {
    "garbage": lambda mu: "not-a-token",
    "another key": lambda mu: mu.sign(mu.claims_for("ann@example.com"), key=new_key()),
    "wrong iss": lambda mu: mu.sign(mu.claims_for("ann@example.com", iss="https://other.test")),
    "wrong aud": lambda mu: mu.sign(mu.claims_for("ann@example.com", aud="someone-else")),
    "expired": lambda mu: mu.sign(mu.claims_for("ann@example.com", exp=1_000_000)),
    "no email": without_claim("email"),
    "no exp": without_claim("exp"),
    "no kid": lambda mu: jwt.encode(mu.claims_for("ann@example.com"), mu.key, algorithm="RS256"),
    "email not a string": lambda mu: mu.sign({**mu.claims_for("ann@example.com"),
                                              "email": ["ann@example.com"]}),
    "empty email": lambda mu: mu.sign(mu.claims_for("  ")),
    "alg none": lambda mu: jwt.encode(mu.claims_for("ann@example.com"), None, algorithm="none",
                                      headers={"kid": KID}),
    "hs256 with public key": hs256_signed_with_public_key,
}


def test_no_header_is_401_and_the_app_is_not_called(spy):
    client, calls = spy
    response = client.get("/api/status")
    assert (response.status_code, response.json()) == (401, SIGN_IN)
    assert calls == []


@pytest.mark.parametrize("case", REJECTED_TOKENS)
def test_a_bad_token_is_401_and_the_app_is_not_called(mu, spy, case):
    client, calls = spy
    response = client.get("/api/status", headers={HEADER: REJECTED_TOKENS[case](mu)})
    assert (response.status_code, response.json()) == (401, SIGN_IN)
    assert calls == []


def test_two_token_headers_are_401(mu, spy):
    client, calls = spy
    token = mu.as_user("ann@example.com")[HEADER]
    response = client.get("/api/status", headers=[(HEADER, token), (HEADER, token)])
    assert (response.status_code, response.json()) == (401, SIGN_IN)
    assert calls == []


def test_the_real_app_refuses_a_request_with_no_token(mu):
    response = mu.client.get("/api/status")
    assert (response.status_code, response.json()) == (401, SIGN_IN)


def test_a_valid_token_reaches_the_app_as_that_user(mu):
    response = mu.client.get("/api/status", headers=mu.as_user("Ann@Example.com "))
    assert response.status_code == 200
    assert response.json()["user"] == {"email": "ann@example.com"}
    assert (config.LIBRARY_DIR / tenant.user_for("ann@example.com").id).is_dir()


def test_a_user_whose_library_cannot_be_opened_gets_a_500_and_others_carry_on(mu, monkeypatch):
    ann = tenant.user_for("ann@example.com")
    real_ensure = jobs.ensure_user

    def ensure(user):
        if user == ann:
            raise OSError("library unreadable")
        real_ensure(user)

    monkeypatch.setattr(jobs, "ensure_user", ensure)
    refused = mu.client.get("/api/status", headers=mu.as_user("ann@example.com"))
    assert (refused.status_code, refused.json()) == (500, auth.LIBRARY_UNAVAILABLE)
    assert refused.headers.get_list("cache-control") == ["no-store"]
    assert mu.client.get("/api/status", headers=mu.as_user("bob@example.com")).status_code == 200


def test_the_header_name_matches_in_any_case(mu, monkeypatch):
    monkeypatch.setattr(config, "AUTH_HEADER", HEADER.upper())
    response = mu.client.get("/api/status", headers=mu.as_user("ann@example.com"))
    assert response.status_code == 200


def test_an_audience_list_containing_ours_is_accepted(mu):
    headers = mu.as_user("ann@example.com", aud=["other", config.AUTH_AUDIENCE])
    assert mu.client.get("/api/status", headers=headers).status_code == 200


def test_healthz_answers_without_a_token(mu):
    response = mu.client.get("/healthz")
    assert (response.status_code, response.json()) == (200, {"ok": True})
    assert mu.client.head("/healthz").status_code == 200


def test_options_needs_a_token(mu):
    response = mu.client.options("/api/status")
    assert (response.status_code, response.json()) == (401, SIGN_IN)


def test_the_token_is_checked_before_any_other_middleware(mu):
    """The slug boundary middleware would answer 400; it must not run unauthenticated."""
    response = mu.client.get("/api/collections/.hidden")
    assert (response.status_code, response.json()) == (401, SIGN_IN)
    signed_in = mu.client.get("/api/collections/.hidden", headers=mu.as_user("ann@example.com"))
    assert signed_in.status_code == 400


def websocket_spy():
    calls: list[str] = []

    async def app(scope, receive, send):
        calls.append(scope["type"])
        await receive()
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send", "text": "hello"})
        await send({"type": "websocket.close", "code": 1000})

    return app, calls


def test_a_websocket_is_refused_in_multi_user_mode(mu):
    app, calls = websocket_spy()
    client = TestClient(auth.IdentityMiddleware(app))
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws", headers=mu.as_user("ann@example.com")):
            pass
    assert refused.value.code == 1008
    assert calls == []


def test_a_websocket_passes_through_in_home_mode():
    app, calls = websocket_spy()
    with TestClient(auth.IdentityMiddleware(app)).websocket_connect("/ws") as socket:
        assert socket.receive_text() == "hello"
    assert calls == ["websocket"]


def test_a_failed_key_fetch_is_401_and_the_next_request_fetches_again(mu, spy, monkeypatch):
    client, calls = spy
    attempts: list[int] = []

    def flaky() -> dict:
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("proxy unreachable")
        return mu.jwks

    monkeypatch.setattr(auth, "fetch_jwks", flaky)
    headers = mu.as_user("ann@example.com")
    first = client.get("/api/status", headers=headers)
    assert (first.status_code, first.json()) == (401, SIGN_IN)
    assert calls == []
    second = client.get("/api/status", headers=headers)
    assert (second.status_code, second.json()) == (200, {"user": "ann@example.com"})
    assert len(attempts) == 2


def test_an_unknown_key_id_refetches_once_a_minute_at_most(mu, spy):
    client, calls = spy
    token = mu.sign(mu.claims_for("ann@example.com"), kid="rotated-away")
    for _ in range(2):
        response = client.get("/api/status", headers={HEADER: token})
        assert (response.status_code, response.json()) == (401, SIGN_IN)
    assert len(mu.fetches) == 1
    assert calls == []


def test_a_slow_fetch_blocks_only_callers_that_need_it(mu, monkeypatch):
    """A cached key never waits; an unknown key waits for the fetch in flight, not a second one."""
    good = mu.sign(mu.claims_for("ann@example.com"))
    assert auth.verify(good) == "ann@example.com"
    rotated = new_key()
    started, release = threading.Event(), threading.Event()
    slow_fetches: list[int] = []

    def slow() -> dict:
        slow_fetches.append(1)
        started.set()
        release.wait(5)
        return {"keys": [*mu.jwks["keys"], public_jwk(rotated, kid="rotated-in")]}

    monkeypatch.setattr(auth, "fetch_jwks", slow)
    monkeypatch.setattr(auth, "REFETCH_SECONDS", 0.0)
    unknown = mu.sign(mu.claims_for("ann@example.com"), key=rotated, kid="rotated-in")
    outcomes: list[str] = []

    def verify_unknown_kid():
        try:
            outcomes.append(auth.verify(unknown))
        except auth.Rejected:
            outcomes.append("rejected")

    fetcher = threading.Thread(target=verify_unknown_kid, daemon=True)
    fetcher.start()
    waiter = threading.Thread(target=verify_unknown_kid, daemon=True)
    try:
        assert started.wait(2)
        verified = threading.Event()
        threading.Thread(target=lambda: auth.verify(good) and verified.set(), daemon=True).start()
        assert verified.wait(2), "a cached key waited on the fetch in flight"
        waiter.start()
        waiter.join(0.3)
        assert waiter.is_alive(), "a caller needing the fetch in flight did not wait for it"
        assert outcomes == []
    finally:
        release.set()
        fetcher.join(5)
        waiter.join(5)
    assert outcomes == ["ann@example.com", "ann@example.com"]
    assert slow_fetches == [1]


def test_a_failed_fetch_keeps_the_cached_key(mu, monkeypatch, caplog):
    good = mu.sign(mu.claims_for("ann@example.com"))
    assert auth.verify(good) == "ann@example.com"

    def unreachable() -> dict:
        raise OSError("proxy unreachable")

    monkeypatch.setattr(auth, "fetch_jwks", unreachable)
    monkeypatch.setattr(auth, "REFETCH_SECONDS", 0.0)
    unknown = mu.sign(mu.claims_for("ann@example.com"), kid="rotated-in")
    with caplog.at_level(logging.WARNING, logger="app.auth"):
        with pytest.raises(auth.Rejected):
            auth.verify(unknown)
    assert auth.verify(good) == "ann@example.com"
    [record] = caplog.records
    assert config.AUTH_JWKS_URL in record.getMessage()
    assert "proxy unreachable" in record.getMessage()
    assert unknown not in record.getMessage()


def test_an_empty_key_set_keeps_the_cached_key(mu, monkeypatch, caplog):
    good = mu.sign(mu.claims_for("ann@example.com"))
    assert auth.verify(good) == "ann@example.com"
    monkeypatch.setattr(auth, "fetch_jwks", lambda: {"keys": []})
    monkeypatch.setattr(auth, "REFETCH_SECONDS", 0.0)
    unknown = mu.sign(mu.claims_for("ann@example.com"), kid="rotated-in")
    with caplog.at_level(logging.WARNING, logger="app.auth"):
        with pytest.raises(auth.Rejected):
            auth.verify(unknown)
    assert auth.verify(good) == "ann@example.com"
    [record] = caplog.records
    assert config.AUTH_JWKS_URL in record.getMessage()
    assert "no usable key" in record.getMessage()


def test_known_keys_are_cached(mu):
    for _ in range(3):
        assert mu.client.get("/api/status", headers=mu.as_user("ann@example.com")).status_code == 200
    assert len(mu.fetches) == 1


# ----------------------------------------------------------------- cross-site

CREDENTIALS = {"username": "ann-tonies", "password": "pw"}


def test_a_foreign_origin_post_is_403_and_changes_nothing(mu):
    headers = mu.as_user("ann@example.com")
    assert mu.client.get("/api/status", headers=headers).status_code == 200
    response = mu.client.post("/api/settings/credentials", json=CREDENTIALS,
                              headers={**headers, "Origin": "https://evil.test"})
    assert (response.status_code, response.json()) == (403, CROSS_SITE)
    with tenant.use(tenant.user_for("ann@example.com")):
        assert db.get_credentials() == ("", "")


def test_a_foreign_origin_is_refused_before_the_token_is_read(spy):
    client, calls = spy
    response = client.post("/api/settings/credentials", headers={"Origin": "https://evil.test"})
    assert (response.status_code, response.json()) == (403, CROSS_SITE)
    assert calls == []


@pytest.mark.parametrize("extra", [
    {"Origin": ORIGIN},
    {},
    {"Origin": ORIGIN, "Host": "10.0.0.5:8080"},
], ids=["our origin", "no origin", "our origin, rewritten host"])
def test_our_origin_or_none_may_post(mu, extra):
    response = mu.client.post("/api/settings/credentials", json=CREDENTIALS,
                              headers={**mu.as_user("ann@example.com"), **extra})
    assert (response.status_code, response.json()) == (200, {"ok": True})


def test_a_foreign_origin_get_is_not_refused(mu):
    headers = {**mu.as_user("ann@example.com"), "Origin": "https://evil.test"}
    assert mu.client.get("/api/status", headers=headers).status_code == 200


# ------------------------------------------------------------------ home mode

def test_home_mode_needs_no_token_and_ignores_origin():
    tenant.ensure_dirs()
    db.init()
    client = TestClient(main.app)
    assert client.get("/api/status").status_code == 200
    response = client.post("/api/settings/credentials", json=CREDENTIALS,
                           headers={"Origin": "https://evil.test"})
    assert (response.status_code, response.json()) == (200, {"ok": True})


# ------------------------------------------------------------- startup checks

REQUIRED = {
    "AUTH_JWKS_URL": "TONIEFI_AUTH_JWKS_URL",
    "AUTH_ISSUER": "TONIEFI_AUTH_ISSUER",
    "AUTH_AUDIENCE": "TONIEFI_AUTH_AUDIENCE",
    "AUTH_HEADER": "TONIEFI_AUTH_HEADER",
    "PUBLIC_ORIGIN": "TONIEFI_PUBLIC_ORIGIN",
    "SECRET_KEY": "TONIEFI_SECRET_KEY",
}


def test_validate_passes_with_nothing_set(monkeypatch):
    monkeypatch.setattr(config, "TONIES_USERNAME", "home-account")
    monkeypatch.setattr(config, "TONIES_PASSWORD", "pw")
    monkeypatch.setattr(config, "UPLOAD_STAGE_DIR", Path("/elsewhere"))
    config.validate()


def test_validate_passes_a_complete_multi_user_config(mu):
    config.validate()


@pytest.mark.parametrize("attribute", REQUIRED)
def test_validate_names_each_missing_required_variable(mu, monkeypatch, attribute):
    monkeypatch.setattr(config, attribute, "")
    with pytest.raises(config.ConfigError, match=REQUIRED[attribute]):
        config.validate()


@pytest.mark.parametrize("attribute, value, named", [
    ("TONIES_USERNAME", "shared", "TONIES_USERNAME"),
    ("TONIES_PASSWORD", "shared", "TONIES_PASSWORD"),
    ("UPLOAD_STAGE_DIR", Path("/stage"), "UPLOAD_STAGE_DIR"),
    ("SECRET_KEY", "not-a-fernet-key", "TONIEFI_SECRET_KEY"),
    ("PUBLIC_ORIGIN", "https://tonie.test/app", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "https://tonie.test/", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "HTTPS://tonie.test", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "https://Tonie.test", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "https://tonie.test:443", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "http://tonie.test:80", "TONIEFI_PUBLIC_ORIGIN"),
    ("PUBLIC_ORIGIN", "tonie.test", "TONIEFI_PUBLIC_ORIGIN"),
    ("LOGOUT_URL", "javascript:alert(1)", "TONIEFI_LOGOUT_URL"),
    ("LOGOUT_URL", "/logout", "TONIEFI_LOGOUT_URL"),
    ("LOGOUT_URL", "ftp://x", "TONIEFI_LOGOUT_URL"),
])
def test_validate_refuses_an_unsafe_multi_user_config(mu, monkeypatch, attribute, value, named):
    monkeypatch.setattr(config, attribute, value)
    with pytest.raises(config.ConfigError, match=named):
        config.validate()


@pytest.mark.parametrize("value", ["https://proxy.test/logout", ""])
def test_validate_accepts_an_https_or_unset_logout_url(mu, monkeypatch, value):
    monkeypatch.setattr(config, "LOGOUT_URL", value)
    config.validate()


def test_validate_accepts_an_origin_with_a_port(mu, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "http://192.168.1.5:8080")
    config.validate()


def test_a_bad_config_stops_startup(mu, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ISSUER", "")
    with pytest.raises(config.ConfigError, match="TONIEFI_AUTH_ISSUER"):
        with mu.client:
            pass


def test_a_complete_multi_user_config_starts(mu):
    with mu.client as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/status", headers=mu.as_user("ann@example.com")).status_code == 200
