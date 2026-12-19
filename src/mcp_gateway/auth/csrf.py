"""Signed session-bound double-submit CSRF tokens (D6).

Adapted from Dispatch ``app/auth/csrf.py``: the ``mcp_csrf`` cookie (not
HttpOnly, readable by the SPA) holds the token and mutating cookie-
authenticated requests must echo it in the ``X-CSRF-Token`` header. The
token is ``nonce.expiry.mac`` where ``mac`` is an HMAC over (version,
binding, nonce, expiry) and the binding is the sha256 of the raw session
cookie value, so a token cannot be transplanted across sessions and any
tampering (including extending the expiry) breaks the MAC. Validation is
constant-time and expiry-aware.

The token codec, session binding and cookie attribute dictionaries come from
the shared ``quoin-auth`` package (EAB-1); this module keeps only the
gateway's policy around them (key, cookie names/flags, TTL, response glue).

Every policy value comes from the explicitly passed
:class:`~mcp_gateway.auth.runtime.AuthRuntime` (one per request or one
captured by the middleware at construction), never from the process
``settings`` singleton.

Deviations from the Dispatch template, and why:

- *Persistent shared secret instead of a per-process one.* Dispatch runs
  single-replica and keeps its secret on ``app.state``. The gateway is
  multi-replica (DB-backed sessions, NOTIFY-converged config), so the key
  is the ``csrf_secret`` setting: generated once by ``ConfigStore``
  seeding, stored encrypted in ``app_secrets``, shared by every replica,
  and applied to the runtime config at startup. No session-signing secret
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

import time
from typing import Any, cast

from fastapi import Request, Response
from quoin_auth import CsrfCodec, cookie_args, session_binding

from mcp_gateway.auth.runtime import AuthRuntime

CSRF_COOKIE = "mcp_csrf"
CSRF_HEADER = "X-CSRF-Token"


def csrf_max_age_seconds(runtime: AuthRuntime) -> int:
    """CSRF token lifetime: aligned with the session it is bound to."""
    return runtime.session_ttl_hours * 3600


def _codec(runtime: AuthRuntime) -> CsrfCodec | None:
    """The codec for the current persistent key, or None when unconfigured."""
    raw = runtime.csrf_secret
    return CsrfCodec(raw.encode("utf-8")) if raw else None


def mint_csrf_token(
    binding: str,
    runtime: AuthRuntime,
    *,
    max_age_seconds: int | None = None,
    now: int | None = None,
) -> str:
    """Mint a token for *binding*; raises when no signing key is configured."""
    codec = _codec(runtime)
    if codec is None:
        raise RuntimeError("csrf_secret is not configured; cannot mint CSRF tokens")
    issued_at = int(time.time()) if now is None else now
    ttl = csrf_max_age_seconds(runtime) if max_age_seconds is None else max_age_seconds
    if ttl <= 0:
        # CsrfCodec rejects non-positive lifetimes. Mint one second earlier
        # instead so the embedded expiry is still issued_at + ttl and callers
        # asking for an already-expired token keep that behaviour.
        return codec.mint(binding, ttl_seconds=1, now=issued_at + ttl - 1)
    return codec.mint(binding, ttl_seconds=ttl, now=issued_at)


def mint_for_session(raw_session_token: str, runtime: AuthRuntime) -> str:
    """Mint a token bound to a just-created session (login/bootstrap/OIDC)."""
    return mint_csrf_token(session_binding(raw_session_token), runtime)


def validate_csrf_token(
    binding: str, token: str | None, runtime: AuthRuntime, *, now: int | None = None
) -> bool:
    """Constant-time check of shape, expiry, and HMAC for *binding*."""
    codec = _codec(runtime)
    if codec is None:
        return False
    return codec.validate(binding, token, now=now)


def csrf_valid_values(
    *,
    runtime: AuthRuntime,
    session_token: str | None,
    csrf_cookie: str | None,
    csrf_header: str | None,
) -> bool:
    """Double-submit check over raw values (middleware and tests)."""
    codec = _codec(runtime)
    if codec is None:
        return False
    return codec.valid_values(
        session_token=session_token, csrf_cookie=csrf_cookie, csrf_header=csrf_header
    )


def csrf_valid(request: Request, runtime: AuthRuntime) -> bool:
    """Double-submit check for a FastAPI request (Dispatch-shaped helper)."""
    return csrf_valid_values(
        runtime=runtime,
        session_token=request.cookies.get(runtime.session_cookie_name),
        csrf_cookie=request.cookies.get(CSRF_COOKIE),
        csrf_header=request.headers.get(CSRF_HEADER),
    )


def _cookie_args(runtime: AuthRuntime, *, max_age: int, httponly: bool) -> dict[str, Any]:
    """One attribute set for the session/CSRF cookie pair (HttpOnly differs)."""
    return cast(
        dict[str, Any],
        cookie_args(
            max_age=max_age,
            httponly=httponly,
            secure=runtime.session_cookie_secure_effective,
            samesite="strict",
            path="/",
        ),
    )


def set_csrf_cookie(response: Response, raw_session_token: str, runtime: AuthRuntime) -> None:
    """Set the SPA-readable CSRF cookie alongside a fresh session cookie.

    Flags follow the session cookie posture (SameSite=strict as
    defense-in-depth, Secure iff ``session_cookie_secure_effective``); only
    ``httponly`` differs, because the SPA must read the value.
    """
    response.set_cookie(
        CSRF_COOKIE,
        mint_for_session(raw_session_token, runtime),
        **_cookie_args(runtime, max_age=csrf_max_age_seconds(runtime), httponly=False),
    )


def clear_csrf_cookie(response: Response, runtime: AuthRuntime) -> None:
    response.set_cookie(
        CSRF_COOKIE,
        "",
        **_cookie_args(runtime, max_age=0, httponly=False),
    )


def set_session_cookie(response: Response, raw_session_token: str, runtime: AuthRuntime) -> None:
    """Set the HttpOnly session cookie and its CSRF companion together.

    The two cookies are one double-submit pair: the CSRF token is bound to
    this exact session value, so they must always be issued together.
    """
    response.set_cookie(
        runtime.session_cookie_name,
        raw_session_token,
        **_cookie_args(runtime, max_age=runtime.session_ttl_hours * 3600, httponly=True),
    )
    set_csrf_cookie(response, raw_session_token, runtime)


def clear_session_cookie(response: Response, runtime: AuthRuntime) -> None:
    """Clear the session cookie and its CSRF companion together.

    They are always cleared as a pair so no stale CSRF token outlives the
    session it is bound to.
    """
    response.set_cookie(
        runtime.session_cookie_name,
        "",
        **_cookie_args(runtime, max_age=0, httponly=True),
    )
    clear_csrf_cookie(response, runtime)


def fresh_set_cookie_header(raw_session_token: str, runtime: AuthRuntime) -> str | None:
    """A ``Set-Cookie`` header value for a fresh token, or None if unconfigured.

    Used by the pure-ASGI middleware, which cannot call ``set_cookie`` on a
    downstream response directly.
    """
    if _codec(runtime) is None:
        return None
    probe = Response()
    set_csrf_cookie(probe, raw_session_token, runtime)
    return probe.headers["set-cookie"]
