"""Double-submit CSRF enforcement for cookie-authenticated writes (D6).

Pure ASGI (like ``metrics``) so long-lived MCP streams are untouched and
the request body is never consumed. Enforcement keys on the *ambient
credential*: a state-changing request that carries the session cookie
must present a matching ``mcp_csrf`` cookie + ``X-CSRF-Token`` header
pair whose HMAC validates against that session (see ``auth.csrf``).
SameSite=strict on the session cookie is defense-in-depth only -- no
decision below consults SameSite or Secure posture.

Bearer API tokens (hub ADR 0022) add one narrow exemption: CSRF is
waived only when the presented Bearer token actually validates in the
database. An invalid, expired or revoked token waives nothing, and
login/logout/OIDC/token-management/setup/bootstrap paths are never
exempt. A validated token calling an always-forbidden family is refused
here with 403 ``scope_forbidden`` (the auth dependency enforces the same
policy again for direct dependency calls).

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
cookie-authenticated, so it carries no gateway authority. Rejections are
403 canonical envelopes (``code="csrf_invalid"``, the legacy ``detail``
string preserved) carrying a freshly minted CSRF cookie bound to the
presented session, so the next attempt with the refreshed cookie
succeeds -- the SPA surfaces a 403 as a normal API error with no silent
retry. Safe ``/api`` responses likewise re-mint when the presented token
is missing/expired, which recovers a cleared CSRF cookie without a
dedicated refresh endpoint.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from http.cookies import SimpleCookie

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.auth.api_tokens import (
    bearer_plaintext,
    is_csrf_never_exempt_path,
    is_token_forbidden,
    normalize_api_path,
    validate_api_token,
)
from mcp_gateway.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    csrf_valid_values,
    fresh_set_cookie_header,
    session_binding,
    validate_csrf_token,
)
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.error_handlers import error_response

logger = logging.getLogger(__name__)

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

    def __init__(
        self,
        app: ASGIApp,
        *,
        runtime_provider: Callable[[], AuthRuntime],
        db_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.app = app
        # Resolved per request: the middleware is built before the app lifespan
        # loads the DB-backed config for direct create_app() callers, and the
        # signing key must never be a stale construction-time copy.
        self.runtime_provider = runtime_provider
        # Bearer validation needs a database read; without a factory no token
        # is ever considered valid (fail closed, CSRF stays enforced).
        self.db_factory = db_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        runtime = self.runtime_provider()
        method = scope.get("method", "GET")
        path = normalize_api_path(scope.get("path", ""))
        headers = _headers(scope)
        cookies = _cookies(headers)
        session_token = cookies.get(runtime.session_cookie_name)
        csrf_cookie = cookies.get(CSRF_COOKIE)

        # API-token policy is an /api concern; agent /mcp requests carry
        # mcpk_ keys and must not cost an extra token lookup here.
        bearer = bearer_plaintext(headers) if path.startswith("/api") else None
        bearer_valid = bearer is not None and await self._bearer_validates(bearer)
        if bearer_valid:
            # Validated bearer: mark the request for Cache-Control: no-store,
            # including the policy 403 below (no authorization is granted).
            scope.setdefault("state", {})["auth_method"] = "token"

        if bearer_valid and is_token_forbidden(method, path):
            response = error_response(
                403,
                "scope_forbidden",
                code="scope_forbidden",
                request_id=(scope.get("state") or {}).get("request_id"),
                instance=path,
            )
            await response(scope, receive, send)
            return

        if method in SAFE_METHODS:
            # Self-heal a missing/expired CSRF cookie on safe /api reads so
            # the next mutation can echo it; never mint for non-API paths.
            if (
                session_token
                and path.startswith("/api")
                and not validate_csrf_token(session_binding(session_token), csrf_cookie, runtime)
            ):
                set_cookie = fresh_set_cookie_header(session_token, runtime)
                if set_cookie is not None:
                    await self.app(scope, receive, self._wrap_send(send, set_cookie))
                    return
            await self.app(scope, receive, send)
            return

        never_exempt = is_csrf_never_exempt_path(path)
        csrf_exempt = bearer_valid and not never_exempt
        if _is_exempt_path(path) or csrf_exempt or not session_token:
            await self.app(scope, receive, send)
            return

        if csrf_valid_values(
            runtime=runtime,
            session_token=session_token,
            csrf_cookie=csrf_cookie,
            csrf_header=headers.get(CSRF_HEADER.lower()),
        ):
            await self.app(scope, receive, send)
            return

        set_cookie = fresh_set_cookie_header(session_token, runtime)
        state = scope.get("state") or {}
        response = error_response(
            403,
            "csrf_invalid",
            code="csrf_invalid",
            request_id=state.get("request_id"),
            instance=path,
            headers={"set-cookie": set_cookie} if set_cookie is not None else None,
        )
        await response(scope, receive, send)

    async def _bearer_validates(self, plaintext: str) -> bool:
        """Whether a Bearer token validates in the database (fail closed)."""
        if self.db_factory is None:
            return False
        try:
            async with self.db_factory() as db:
                return await validate_api_token(db, plaintext) is not None
        except Exception:  # noqa: BLE001 - errors mean "not valid", never a bypass
            logger.exception("bearer token validation failed; treating it as invalid")
            return False

    @staticmethod
    def _wrap_send(send: Send, set_cookie: str) -> Send:
        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = _with_set_cookie(message, set_cookie)
            await send(message)

        return send_wrapper
