"""Who a request belongs to, in multi-user mode.

An identity proxy in front of the app signs a short-lived token per request
and passes it in a configured header. IdentityMiddleware verifies that token
against the proxy's published keys and makes its `email` the current user for
the rest of the request. Home mode passes every request through untouched.

This is pure ASGI on purpose: the user is set in the request's own task, so it
is copied into the thread that runs a sync route and covers the /static mount.
"""
from __future__ import annotations

import logging
import threading
import time

import httpx
import jwt
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from . import config, jobs, quota, tenant

# Asymmetric only, and always this list: the token never chooses its algorithm.
ALGORITHMS = ["RS256", "ES256"]
# An unknown key id refetches the key set at most this often.
REFETCH_SECONDS = 60.0
FETCH_TIMEOUT_SECONDS = 10.0

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

SIGN_IN_REQUIRED = {"detail": "Sign in required."}
CROSS_SITE_REFUSED = {"detail": "Cross-site request refused."}
UPLOAD_SIZE_REQUIRED = {"detail": "Upload size is required."}
LIBRARY_UNAVAILABLE = {"detail": "Your library could not be opened. Try again later."}

UPLOAD_PATH = "/api/uploads/prepare"

NO_STORE = {"Cache-Control": "no-store"}


def _refusal(body: dict, status_code: int) -> JSONResponse:
    return JSONResponse(body, status_code=status_code, headers=NO_STORE)


def _private(send):
    """Mark every response private: each user fetches the same URLs, so a
    shared cache in front must never hand one user's copy to another."""

    async def send_private(message):
        if message["type"] == "http.response.start":
            headers = list(message.get("headers", []))
            for index, (name, value) in enumerate(headers):
                if name.lower() == b"cache-control":
                    lowered = value.lower()
                    if b"private" not in lowered and b"no-store" not in lowered:
                        headers[index] = (name, b"private, " + value)
                    break
            else:
                headers.append((b"cache-control", b"private"))
            message = {**message, "headers": headers}
        await send(message)

    return send_private


class Rejected(Exception):
    """The token does not prove who the caller is. Never says which check failed."""


_keys: dict[str, jwt.PyJWK] = {}
_last_fetch: float | None = None
_fetching = False
# Guards the three above. Never held across the network fetch.
_keys_lock = threading.Lock()
# Signalled when a fetch finishes, for callers waiting on the one in flight.
_fetch_done = threading.Condition(_keys_lock)
# A caller waiting on a fetch in flight gives up this long after it could have timed out.
WAIT_MARGIN_SECONDS = 2.0

log = logging.getLogger(__name__)


def fetch_jwks() -> dict:
    response = httpx.get(config.AUTH_JWKS_URL, timeout=FETCH_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def reset_keys() -> None:
    global _last_fetch, _fetching
    with _keys_lock:
        _keys.clear()
        _last_fetch = None
        _fetching = False
        _fetch_done.notify_all()


def _usable_keys(jwks: dict) -> dict[str, jwt.PyJWK]:
    """The signing keys in a key set that have an id and an allowed algorithm."""
    keys: dict[str, jwt.PyJWK] = {}
    for entry in jwks.get("keys", []) if isinstance(jwks, dict) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("kid"), str):
            continue
        if entry.get("use", "sig") != "sig":
            continue
        try:
            key = jwt.PyJWK(entry)
        except (jwt.PyJWTError, ValueError, TypeError):
            continue
        if key.algorithm_name in ALGORITHMS:
            keys[entry["kid"]] = key
    return keys


def _key_for(kid: str) -> jwt.PyJWK:
    """A cached key by id; an unknown id refetches the set, at most once a minute.

    The throttle only applies once a fetch has produced keys, so a proxy that
    was unreachable at first sign-in is retried on the next request. One fetch
    runs at a time and the lock is not held across it: a cached key never waits
    on the network, and a caller needing a fetch while one is in flight waits
    for that fetch (bounded) and then looks again. A fetch that fails or yields
    no usable key keeps the keys already cached.
    """
    global _last_fetch, _fetching
    with _keys_lock:
        key = _keys.get(kid)
        if key is not None:
            return key
        if _fetching:
            _fetch_done.wait_for(lambda: not _fetching,
                                 timeout=FETCH_TIMEOUT_SECONDS + WAIT_MARGIN_SECONDS)
            key = _keys.get(kid)
            if key is None:
                raise Rejected
            return key
        now = time.monotonic()
        if _keys and _last_fetch is not None and now - _last_fetch < REFETCH_SECONDS:
            raise Rejected
        _fetching = True
        _last_fetch = now
    fetched: dict[str, jwt.PyJWK] = {}
    try:
        fetched = _usable_keys(fetch_jwks())
        if not fetched:
            log.warning("JWKS fetch from %s returned no usable key", config.AUTH_JWKS_URL)
    except Exception as exc:
        # Leaves `fetched` empty: the cached keys stay, this caller is Rejected.
        log.warning("JWKS fetch from %s failed: %s", config.AUTH_JWKS_URL, exc)
    finally:
        with _keys_lock:
            _fetching = False
            if fetched:
                _keys.clear()
                _keys.update(fetched)
            key = _keys.get(kid)
            _fetch_done.notify_all()
    if key is None:
        raise Rejected
    return key


def verify(token: str) -> str:
    """The caller's email from a valid token, lower-cased; otherwise Rejected."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise Rejected from exc
    kid = header.get("kid")
    if header.get("alg") not in ALGORITHMS or not isinstance(kid, str):
        raise Rejected
    key = _key_for(kid)
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=ALGORITHMS,
            audience=config.AUTH_AUDIENCE,
            issuer=config.AUTH_ISSUER,
            options={"require": ["exp", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise Rejected from exc
    email = claims.get("email")
    if not isinstance(email, str) or not email.strip():
        raise Rejected
    return email.strip().lower()


class IdentityMiddleware:
    """Set the current user from the proxy's token, or refuse the request.

    Also refuses an upload past the user's storage cap before its body is read,
    and marks every response private; its own refusals are no-store.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or not tenant.multi_user():
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # The app has no WebSocket routes; refuse rather than leave one unguarded.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return
        send = _private(send)
        method = scope["method"]
        if method in ("GET", "HEAD") and scope["path"] == "/healthz":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if method not in SAFE_METHODS and any(
            origin != config.PUBLIC_ORIGIN for origin in headers.getlist("origin")
        ):
            await _refusal(CROSS_SITE_REFUSED, 403)(scope, receive, send)
            return
        tokens = headers.getlist(config.AUTH_HEADER)
        try:
            if len(tokens) != 1:
                raise Rejected
            email = await run_in_threadpool(verify, tokens[0])
        except Rejected:
            await _refusal(SIGN_IN_REQUIRED, 401)(scope, receive, send)
            return
        user = tenant.user_for(email)
        try:
            await run_in_threadpool(jobs.ensure_user, user)
        except Exception:  # noqa: BLE001 - this user's folder is broken; nobody else's is
            log.exception("Could not prepare user %s", user.id)
            await _refusal(LIBRARY_UNAVAILABLE, 500)(scope, receive, send)
            return
        context = tenant.set_current(user)
        try:
            if method == "POST" and scope["path"] == UPLOAD_PATH:
                refusal = await run_in_threadpool(_upload_refusal, headers)
                if refusal is not None:
                    await refusal(scope, receive, send)
                    return
            await self.app(scope, receive, send)
        finally:
            tenant.reset_current(context)


def _upload_refusal(headers: Headers) -> JSONResponse | None:
    """Refuse an upload past the current user's cap from its declared size alone.

    Form parsing spools the whole body into a temp folder every user shares, so
    this answers before a byte of the body is read.
    """
    if quota.limit() is None:
        return None
    declared = headers.getlist("content-length")
    if len(declared) != 1 or not (declared[0].isascii() and declared[0].isdigit()):
        return _refusal(UPLOAD_SIZE_REQUIRED, 411)
    try:
        quota.check_room(int(declared[0]))
    except quota.LibraryFull as full:
        return _refusal({"detail": str(full)}, 413)
    return None
