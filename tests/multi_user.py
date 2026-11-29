"""Run the real app in multi-user mode behind a fake identity proxy."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import auth, config, main

HEADER = "X-Test-Identity"
ORIGIN = "https://tonie.test"
ISSUER = "https://idp.test"
AUDIENCE = "toniefi-test"
KID = "test-key"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_jwk(key: rsa.RSAPrivateKey, kid: str = KID) -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {**jwk, "kid": kid, "alg": "RS256", "use": "sig"}


def multi_user_app(monkeypatch) -> SimpleNamespace:
    """Configure every multi-user variable and return a client and a token maker.

    The client is not entered as a context manager, so no worker threads start.
    `fetches` counts calls to the patched `auth.fetch_jwks`.
    """
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    monkeypatch.setattr(config, "AUTH_ISSUER", ISSUER)
    monkeypatch.setattr(config, "AUTH_AUDIENCE", AUDIENCE)
    monkeypatch.setattr(config, "AUTH_HEADER", HEADER)
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setattr(config, "SECRET_KEY", Fernet.generate_key().decode())
    signing_key = new_key()
    jwks = {"keys": [public_jwk(signing_key)]}
    fetches: list[float] = []

    def fetch_jwks() -> dict:
        fetches.append(time.monotonic())
        return jwks

    monkeypatch.setattr(auth, "fetch_jwks", fetch_jwks)
    auth.reset_keys()

    def sign(claims: dict, key: rsa.RSAPrivateKey | None = None, kid: str | None = None) -> str:
        return jwt.encode(claims, key or signing_key, algorithm="RS256", headers={"kid": kid or KID})

    def claims_for(email: str, **overrides) -> dict:
        now = int(time.time())
        return {"iss": ISSUER, "aud": AUDIENCE, "email": email, "iat": now, "exp": now + 300, **overrides}

    def as_user(email: str, **claim_overrides) -> dict:
        return {HEADER: sign(claims_for(email, **claim_overrides))}

    return SimpleNamespace(
        client=TestClient(main.app),
        as_user=as_user,
        sign=sign,
        claims_for=claims_for,
        key=signing_key,
        jwks=jwks,
        fetches=fetches,
    )
