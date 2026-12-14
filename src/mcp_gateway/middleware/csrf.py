"""Double-submit CSRF enforcement for cookie-authenticated writes (D6).

Pure ASGI (like ``metrics``) so long-lived MCP streams are untouched and
the request body is never consumed. Enforcement keys on the *ambient
credential*: a state-changing request that carries the session cookie
must present a matching ``mcp_csrf`` cookie + ``X-CSRF-Token`` header
pair whose HMAC validates against that session (see ``auth.csrf``).
SameSite=strict on the session cookie is defense-in-depth only -- no
decision below consults SameSite or Secure posture.

Exemptions, each because the request does not authenticate by ambient
cookie (the route handler remains the authority in every case):

- safe methods (GET/HEAD/OPTIONS);
- ``/api/auth/login`` and ``/api/admin/bootstrap``: session-establishing
  endpoints, reachable before any CSRF cookie can exist;
- ``/healthz``, ``/readyz``, ``/metrics``: unauthenticated probes/scrapes;
- ``/mcp`` subtree: agent endpoint authenticated by Bearer API key or
  OAuth JWT in ``AgentAuthMiddleware`` (mounted on the MCP sub-app);
  browsers cannot be made to send those credentials cross-site;
- ``/oauth/`` and ``/.well-known/``: OAuth/AS-facade and public skill
  catalog protocol endpoints, no session-cookie auth;
- ``/api/approvals/``: HITL decision callbacks authenticated by a
  one-time HMAC-signed token, never by session cookie;
- any request with **no session cookie**: there is no ambient credential
  to abuse (bearer/public/session-establishing callers land here), and
  the route auth layer answers 401/403 itself.

WebSocket scopes pass through: the only WS route is the Vite dev
proxy in ``frontend.py``, registered only when ``_use_vite()`` holds
(dev mode; in dist mode no WebSocket route exists) and not
cookie-authenticated, so it carries no gateway authority. Rejections are 403 ``{"detail":
"csrf_invalid"}`` (the gateway house shape) carrying a freshly minted
CSRF cookie bound to the presented session, so the next attempt with
the refreshed cookie succeeds -- the SPA surfaces a 403 as a normal API
error with no silent retry. Safe ``/api`` responses likewise re-mint
when the presented token is missing/expired, which recovers a cleared
CSRF cookie without a dedicated refresh endpoint.
"""

from __future__ import annotations

import json
from http.cookies import SimpleCookie

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    csrf_valid_values,
    fresh_set_cookie_header,
    session_binding,
    validate_csrf_token,
)
from mcp_gateway.config import settings

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_EXEMPT_EXACT_PATHS = frozenset(
    {
        "/api/auth/login",
        "/api/admin/bootstrap",
        "/healthz",
        "/readyz",
        "/metrics",
    }
)
# Prefixes carry a trailing slash except the bare-segment "/mcp".
_EXEMPT_PREFIXES = ("/mcp", "/oauth/", "/.well-known/", "/api/approvals/")


def _is_exempt_path(path: str) -> bool:
    if path in _EXEMPT_EXACT_PATHS:
        return True
    for prefix in _EXEMPT_PREFIXES:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def _headers(scope: Scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in scope.get("headers", []):
        out[key.decode("latin-1").lower()] = value.decode("latin-1")
    return out


def _cookies(headers: dict[str, str]) -> dict[str, str]:
    jar = SimpleCookie()
    try:
        jar.load(headers.get("cookie", ""))
    except Exception:  # noqa: BLE001 - a malformed Cookie header means no cookies
        return {}
    return {name: morsel.value for name, morsel in jar.items()}


def _with_set_cookie(message: Message, set_cookie: str) -> Message:
    headers = [(k, v) for k, v in message.get("headers", [])]
    headers.append((b"set-cookie", set_cookie.encode("latin-1")))
    return {**message, "headers": headers}


class CsrfMiddleware:
    """Reject cookie-authenticated mutations without a valid CSRF token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET")
        path = scope.get("path", "")
        headers = _headers(scope)
        cookies = _cookies(headers)
        session_token = cookies.get(settings.session_cookie_name)
        csrf_cookie = cookies.get(CSRF_COOKIE)

        if method in SAFE_METHODS:
            # Self-heal a missing/expired CSRF cookie on safe /api reads so
            # the next mutation can echo it; never mint for non-API paths.
            if (
                session_token
                and path.startswith("/api")
                and not validate_csrf_token(session_binding(session_token), csrf_cookie)
            ):
                set_cookie = fresh_set_cookie_header(session_token)
                if set_cookie is not None:
                    await self.app(scope, receive, self._wrap_send(send, set_cookie))
                    return
            await self.app(scope, receive, send)
            return

        if _is_exempt_path(path) or not session_token:
            await self.app(scope, receive, send)
            return

        if csrf_valid_values(
            session_token=session_token,
            csrf_cookie=csrf_cookie,
            csrf_header=headers.get(CSRF_HEADER.lower()),
        ):
            await self.app(scope, receive, send)
            return

        body = json.dumps({"detail": "csrf_invalid"}).encode("utf-8")
        response_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        set_cookie = fresh_set_cookie_header(session_token)
        if set_cookie is not None:
            response_headers.append((b"set-cookie", set_cookie.encode("latin-1")))
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": response_headers,
            }
        )
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _wrap_send(send: Send, set_cookie: str) -> Send:
        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = _with_set_cookie(message, set_cookie)
            await send(message)

        return send_wrapper
