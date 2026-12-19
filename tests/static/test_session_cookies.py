"""XAPP-06: shared session-cookie helpers (session + CSRF companion).

The session cookie and its double-submit CSRF companion are always
issued and cleared together; these tests pin the attributes (and their
order) so the extraction from admin_auth/OIDC stays behavior-identical.

Policy comes from an explicit ``AuthRuntime``; no test patches module settings.
"""

from __future__ import annotations

import pytest
from fastapi import Response

from mcp_gateway.auth.csrf import (
    CSRF_COOKIE,
    clear_session_cookie,
    session_binding,
    set_session_cookie,
    validate_csrf_token,
)
from mcp_gateway.auth.runtime import AuthRuntime

_TEST_SECRET = "unit-test-session-cookie-secret-not-for-production"
_RAW = "raw-session-token-for-cookie-tests"


def _runtime(*, secure: bool = False, ttl_hours: int = 12) -> AuthRuntime:
    return AuthRuntime(
        csrf_secret=_TEST_SECRET,
        session_cookie_secure=secure,
        session_ttl_hours=ttl_hours,
    )


def _cookies(response: Response) -> dict[str, str]:
    """Map cookie name -> "value; attributes" for every Set-Cookie header."""
    parsed: dict[str, str] = {}
    for header in response.headers.getlist("set-cookie"):
        name, _, rest = header.partition("=")
        parsed[name] = rest
    return parsed


def test_set_session_cookie_sets_session_and_csrf_pair() -> None:
    runtime = _runtime()
    response = Response()
    set_session_cookie(response, _RAW, runtime)

    cookies = _cookies(response)
    assert set(cookies) == {runtime.session_cookie_name, CSRF_COOKIE}

    session = f"{runtime.session_cookie_name}={cookies[runtime.session_cookie_name]}"
    assert session.startswith(f"{runtime.session_cookie_name}={_RAW};")
    assert f"Max-Age={runtime.session_ttl_hours * 3600}" in session
    assert "HttpOnly" in session
    assert "SameSite=strict" in session
    assert "Path=/" in session

    csrf_value = cookies[CSRF_COOKIE].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_RAW), csrf_value, runtime)


def test_clear_session_cookie_clears_session_and_csrf_pair() -> None:
    runtime = _runtime()
    response = Response()
    clear_session_cookie(response, runtime)

    cookies = _cookies(response)
    assert set(cookies) == {runtime.session_cookie_name, CSRF_COOKIE}
    for name in (runtime.session_cookie_name, CSRF_COOKIE):
        header = f"{name}={cookies[name]}"
        assert header.startswith(f'{name}="";')
        assert "Max-Age=0" in header
        assert "Path=/" in header
        assert "SameSite=strict" in header

    session = f"{runtime.session_cookie_name}={cookies[runtime.session_cookie_name]}"
    assert "HttpOnly" in session


@pytest.mark.parametrize("secure", [False, True])
def test_secure_flag_follows_session_cookie_setting(secure: bool) -> None:
    runtime = _runtime(secure=secure)

    response = Response()
    set_session_cookie(response, _RAW, runtime)
    for header in response.headers.getlist("set-cookie"):
        assert ("Secure" in header) is secure, header

    response = Response()
    clear_session_cookie(response, runtime)
    for header in response.headers.getlist("set-cookie"):
        assert ("Secure" in header) is secure, header


def test_session_set_cookie_golden_matches_pre_refactor_admin_helper() -> None:
    # Attributes, order and formatting the pre-refactor
    # api.admin_auth._set_session_cookie emitted for the same settings
    # (LAN HTTP default, 12h TTL, default cookie name).
    runtime = _runtime(secure=False, ttl_hours=12)

    response = Response()
    set_session_cookie(response, "fixed-token", runtime)

    headers = response.headers.getlist("set-cookie")
    assert headers[0] == (
        "mcp_admin_session=fixed-token; HttpOnly; Max-Age=43200; Path=/; SameSite=strict"
    )
    assert headers[1].startswith("mcp_csrf=")
