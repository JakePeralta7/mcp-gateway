"""Signed session-bound double-submit CSRF tokens (D6).

Adapted from Dispatch ``app/auth/csrf.py``: the ``mcp_csrf`` cookie (not
HttpOnly, readable by the SPA) holds the token and mutating cookie-
authenticated requests must echo it in the ``X-CSRF-Token`` header. The
token is ``nonce.expiry.mac`` where ``mac`` is an HMAC over (version,
binding, nonce, expiry) and the binding is the sha256 of the raw session
cookie value, so a token cannot be transplanted across sessions and any
tampering (including extending the expiry) breaks the MAC. Validation is
constant-time and expiry-aware.

Deviations from the Dispatch template, and why:

- *Persistent shared secret instead of a per-process one.* Dispatch runs
  single-replica and keeps its secret on ``app.state``. The gateway is
  multi-replica (DB-backed sessions, NOTIFY-converged config), so the key
  is the ``csrf_secret`` setting: generated once by ``ConfigStore``
  seeding, stored encrypted in ``app_secrets``, shared by every replica,
  and applied to ``settings`` at startup. No session-signing secret
  exists to reuse (sessions are opaque DB tokens, checked by hash);
  ``approval_secret`` signs HITL links and stays purpose-separated so
  rotating one key does not silently invalidate the other protocol.
  Rotating ``csrf_secret`` invalidates outstanding CSRF tokens (they are
  re-minted by the middleware/issuance paths below); the fresh token on
  the 403 response lets the next attempt succeed.
- *Embedded expiry instead of cookie-age only.* The expiry is inside the
  MACed payload, so an expired token is rejected server-side even if a
  stale cookie/header pair survives. The lifetime tracks
  ``session_ttl_hours`` so the token dies with its session.
- *No refresh endpoint.* Dispatch exposes ``GET /auth/csrf`` plus a
  retry-once client. The gateway client surfaces a 403 as a normal API
  error with no retry loop (D6 brief), and a new route would churn the
  committed OpenAPI snapshot; instead the middleware mints a fresh token
  onto safe ``/api`` responses when the presented one is missing/invalid
  and onto every ``csrf_invalid`` response.

The secret is never logged and never has a committed fallback: with no
key configured, validation fails closed and minting raises.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from fastapi import Request, Response

from mcp_gateway.config import settings

CSRF_COOKIE = "mcp_csrf"
CSRF_HEADER = "X-CSRF-Token"
_TOKEN_VERSION = "gateway-csrf-v1"
_MAX_TOKEN_LEN = 256


def csrf_max_age_seconds() -> int:
    """CSRF token lifetime: aligned with the session it is bound to."""
    return settings.session_ttl_hours * 3600


def _signing_key() -> bytes | None:
    raw = settings.csrf_secret
    return raw.encode("utf-8") if raw else None


def _constant_time_equals(left: str | None, right: str | None) -> bool:
    """Constant-time text equality that never raises on non-ASCII input."""
    if left is None or right is None:
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def session_binding(raw_session_token: str | None) -> str:
    if not raw_session_token:
        return "anonymous"
    digest = hashlib.sha256(raw_session_token.encode("utf-8")).hexdigest()
    return f"session:{digest}"


def _expected_mac(key: bytes, binding: str, nonce: str, expiry: int) -> str:
    return hmac.new(
        key,
        f"{_TOKEN_VERSION}|{binding}|{nonce}|{expiry}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def mint_csrf_token(
    binding: str,
    *,
    max_age_seconds: int | None = None,
    now: int | None = None,
) -> str:
    """Mint a token for *binding*; raises when no signing key is configured."""
    key = _signing_key()
    if key is None:
        raise RuntimeError("csrf_secret is not configured; cannot mint CSRF tokens")
    issued_at = int(time.time()) if now is None else now
    ttl = csrf_max_age_seconds() if max_age_seconds is None else max_age_seconds
    expiry = issued_at + ttl
    nonce = secrets.token_urlsafe(16)
    mac = _expected_mac(key, binding, nonce, expiry)
    return f"{nonce}.{expiry}.{mac}"


def mint_for_session(raw_session_token: str) -> str:
    """Mint a token bound to a just-created session (login/bootstrap/OIDC)."""
    return mint_csrf_token(session_binding(raw_session_token))


def validate_csrf_token(binding: str, token: str | None, *, now: int | None = None) -> bool:
    """Constant-time check of shape, expiry, and HMAC for *binding*."""
    key = _signing_key()
    if key is None or not token or len(token) > _MAX_TOKEN_LEN or not token.isascii():
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    nonce, raw_expiry, mac = parts
    if not nonce or not mac:
        return False
    try:
        expiry = int(raw_expiry)
    except ValueError:
        return False
    current = int(time.time()) if now is None else now
    if expiry < current:
        return False
    return _constant_time_equals(mac, _expected_mac(key, binding, nonce, expiry))


def csrf_valid_values(
    *, session_token: str | None, csrf_cookie: str | None, csrf_header: str | None
) -> bool:
    """Double-submit check over raw values (middleware and tests)."""
    if not csrf_cookie or not csrf_header:
        return False
    if not _constant_time_equals(csrf_cookie, csrf_header):
        return False
    return validate_csrf_token(session_binding(session_token), csrf_cookie)


def csrf_valid(request: Request) -> bool:
    """Double-submit check for a FastAPI request (Dispatch-shaped helper)."""
    return csrf_valid_values(
        session_token=request.cookies.get(settings.session_cookie_name),
        csrf_cookie=request.cookies.get(CSRF_COOKIE),
        csrf_header=request.headers.get(CSRF_HEADER),
    )


def _cookie_args(*, max_age: int, httponly: bool) -> dict[str, Any]:
    """One attribute set for the session/CSRF cookie pair (HttpOnly differs)."""
    return {
        "path": "/",
        "max_age": max_age,
        "httponly": httponly,
        "secure": settings.session_cookie_secure_effective,
        "samesite": "strict",
    }


def set_csrf_cookie(response: Response, raw_session_token: str) -> None:
    """Set the SPA-readable CSRF cookie alongside a fresh session cookie.

    Flags follow the session cookie posture (SameSite=strict as
    defense-in-depth, Secure iff ``session_cookie_secure_effective``);
    only ``httponly`` differs, because the SPA must read the value.
    """
    response.set_cookie(
        CSRF_COOKIE,
        mint_for_session(raw_session_token),
        **_cookie_args(max_age=csrf_max_age_seconds(), httponly=False),
    )


def clear_csrf_cookie(response: Response) -> None:
    response.set_cookie(
        CSRF_COOKIE,
        "",
        **_cookie_args(max_age=0, httponly=False),
    )


def set_session_cookie(response: Response, raw_session_token: str) -> None:
    """Set the HttpOnly session cookie and its CSRF companion together.

    The two cookies are one double-submit pair: the CSRF token is bound to
    this exact session value, so they must always be issued together.
    """
    response.set_cookie(
        settings.session_cookie_name,
        raw_session_token,
        **_cookie_args(max_age=settings.session_ttl_hours * 3600, httponly=True),
    )
    set_csrf_cookie(response, raw_session_token)


def clear_session_cookie(response: Response) -> None:
    """Clear the session cookie and its CSRF companion together.

    They are always cleared as a pair so no stale CSRF token outlives the
    session it is bound to.
    """
    response.set_cookie(
        settings.session_cookie_name,
        "",
        **_cookie_args(max_age=0, httponly=True),
    )
    clear_csrf_cookie(response)


def fresh_set_cookie_header(raw_session_token: str) -> str | None:
    """A ``Set-Cookie`` header value for a fresh token, or None if unconfigured.

    Used by the pure-ASGI middleware, which cannot call ``set_cookie`` on a
    downstream response directly.
    """
    if _signing_key() is None:
        return None
    probe = Response()
    set_csrf_cookie(probe, raw_session_token)
    return probe.headers["set-cookie"]
