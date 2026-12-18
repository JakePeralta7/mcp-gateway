"""XAPP-06: shared session-cookie helpers (session + CSRF companion).

The session cookie and its double-submit CSRF companion are always
issued and cleared together; these tests pin the attributes (and their
order) so the extraction from admin_auth/OIDC stays behavior-identical.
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
from mcp_gateway.config import settings

_TEST_SECRET = "unit-test-session-cookie-secret-not-for-production"
_RAW = "raw-session-token-for-cookie-tests"


@pytest.fixture(autouse=True)
def _csrf_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "csrf_secret", _TEST_SECRET)


def _cookies(response: Response) -> dict[str, str]:
    """Map cookie name -> "value; attributes" for every Set-Cookie header."""
    parsed: dict[str, str] = {}
    for header in response.headers.getlist("set-cookie"):
        name, _, rest = header.partition("=")
        parsed[name] = rest
    return parsed


def test_set_session_cookie_sets_session_and_csrf_pair() -> None:
    response = Response()
    set_session_cookie(response, _RAW)

    cookies = _cookies(response)
    assert set(cookies) == {settings.session_cookie_name, CSRF_COOKIE}

    session = f"{settings.session_cookie_name}={cookies[settings.session_cookie_name]}"
    assert session.startswith(f"{settings.session_cookie_name}={_RAW};")
    assert f"Max-Age={settings.session_ttl_hours * 3600}" in session
    assert "HttpOnly" in session
    assert "SameSite=strict" in session
    assert "Path=/" in session

    csrf_value = cookies[CSRF_COOKIE].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_RAW), csrf_value)


def test_clear_session_cookie_clears_session_and_csrf_pair() -> None:
    response = Response()
    clear_session_cookie(response)

    cookies = _cookies(response)
    assert set(cookies) == {settings.session_cookie_name, CSRF_COOKIE}
    for name in (settings.session_cookie_name, CSRF_COOKIE):
        header = f"{name}={cookies[name]}"
        assert header.startswith(f'{name}="";')
        assert "Max-Age=0" in header
        assert "Path=/" in header
        assert "SameSite=strict" in header

    session = f"{settings.session_cookie_name}={cookies[settings.session_cookie_name]}"
    assert "HttpOnly" in session


@pytest.mark.parametrize("secure", [False, True])
def test_secure_flag_follows_session_cookie_setting(
    monkeypatch: pytest.MonkeyPatch, secure: bool
) -> None:
    monkeypatch.setattr(settings, "session_cookie_secure", secure)

    response = Response()
    set_session_cookie(response, _RAW)
    for header in response.headers.getlist("set-cookie"):
        assert ("Secure" in header) is secure, header

    response = Response()
    clear_session_cookie(response)
    for header in response.headers.getlist("set-cookie"):
        assert ("Secure" in header) is secure, header


def test_session_set_cookie_golden_matches_pre_refactor_admin_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Attributes, order and formatting the pre-refactor
    # api.admin_auth._set_session_cookie emitted for the same settings
    # (LAN HTTP default, 12h TTL, default cookie name).
    monkeypatch.setattr(settings, "session_cookie_secure", False)
    monkeypatch.setattr(settings, "session_ttl_hours", 12)

    response = Response()
    set_session_cookie(response, "fixed-token")

    headers = response.headers.getlist("set-cookie")
    assert headers[0] == (
        "mcp_admin_session=fixed-token; HttpOnly; Max-Age=43200; Path=/; SameSite=strict"
    )
    assert headers[1].startswith("mcp_csrf=")
