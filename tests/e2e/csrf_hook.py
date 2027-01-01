"""SPA-mirroring CSRF attach for the e2e TestClient (D6 fix round 1).

Extracted from `conftest.py` so the bare-session cookie flow is unit-
testable without the live stack (`tests/static/test_csrf.py`). The
round-0 hook only updated the cookie jar, but httpx bakes the request
`Cookie` header from the jar *before* request event hooks run, so a
hook-minted token never reached the server on the first bare-session
mutation, and jar/domain duplicates later raised `CookieConflict`.
This helper therefore works headers-direct:

- reads the session value from the already-baked request `Cookie`
  header (falling back to a first-match jar scan, never `Cookies.get`,
  which raises `CookieConflict` on duplicate names),
- mints a fresh token for that session (always valid, no jar read of
  any existing CSRF cookie),
- sets both the `X-CSRF-Token` header and the `mcp_csrf` pair inside
  the in-flight request `Cookie` header,
- syncs the jar to exactly one `mcp_csrf` entry on the `testserver`
  domain responses use, deleting any stray same-name cookies first.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

CSRF_COOKIE = "mcp_csrf"
CSRF_HEADER = "X-CSRF-Token"
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# TestClient response cookies land on this host; keep the jar in sync there.
_JAR_DOMAIN = "testserver"


def cookie_value(header: str, name: str) -> str | None:
    """First `name=value` pair in a raw Cookie header, or None."""
    for part in header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            return value
    return None


def with_cookie(header: str, name: str, value: str) -> str:
    """Cookie header with `name` replaced (exactly once) by `value`."""
    parts = [
        part.strip()
        for part in header.split(";")
        if part.strip() and part.strip().partition("=")[0] != name
    ]
    parts.append(f"{name}={value}")
    return "; ".join(parts)


def _jar_first(cookies: httpx.Cookies, name: str) -> str | None:
    """First jar value for *name* (iteration avoids CookieConflict)."""
    for cookie in cookies.jar:
        if cookie.name == name:
            return cookie.value
    return None


def sync_csrf_cookie(cookies: httpx.Cookies, value: str) -> None:
    """Leave exactly one CSRF cookie in the jar, on the response domain."""
    # Newer http.cookiejar versions rewrite the single-label TestClient host
    # ``testserver`` to ``testserver.local``; mirror the session cookie's
    # domain so the helper's cookie and response-issued cookies share a jar
    # slot instead of lingering as duplicates.
    domain = next(
        (cookie.domain for cookie in cookies.jar if cookie.domain and cookie.name != CSRF_COOKIE),
        _JAR_DOMAIN,
    )
    for cookie in list(cookies.jar):
        if cookie.name == CSRF_COOKIE:
            cookies.delete(CSRF_COOKIE, domain=cookie.domain or "", path=cookie.path or "/")
    cookies.set(CSRF_COOKIE, value, domain=domain, path="/")


def attach_csrf_header(
    request: httpx.Request,
    cookies: httpx.Cookies,
    *,
    session_cookie_name: str,
    mint: Callable[[str], str],
) -> None:
    """Echo a session-bound CSRF token on a mutating request, in-flight.

    No-ops for safe methods, requests already carrying the header, and
    requests with no session cookie anywhere (bearer/public/
    session-establishing callers).
    """
    if request.method not in MUTATING_METHODS:
        return
    if CSRF_HEADER in request.headers:
        return
    cookie_header = request.headers.get("cookie", "")
    session = cookie_value(cookie_header, session_cookie_name) or _jar_first(
        cookies, session_cookie_name
    )
    if not session:
        return
    token = mint(session)
    request.headers[CSRF_HEADER] = token
    request.headers["cookie"] = with_cookie(cookie_header, CSRF_COOKIE, token)
    sync_csrf_cookie(cookies, token)
