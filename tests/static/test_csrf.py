"""D6 CSRF: token roundtrip/tamper/expiry/binding + middleware matrix.

Service-free: a mini FastAPI app behind CsrfMiddleware stands in for the
representative route families (admin write, logout, login/bootstrap,
signed-token approvals, OAuth protocol, bearer MCP, probes).
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from mcp_gateway.auth.csrf import (
    CSRF_COOKIE,
    CSRF_HEADER,
    csrf_valid_values,
    mint_csrf_token,
    mint_for_session,
    session_binding,
    set_csrf_cookie,
    validate_csrf_token,
)
from mcp_gateway.config import settings
from mcp_gateway.middleware.csrf import CsrfMiddleware
from mcp_gateway.middleware.registry import MIDDLEWARE_SPECS

_TEST_SECRET = "unit-test-csrf-secret-not-for-production"
_SESSION_A = "raw-session-a-token"
_SESSION_B = "raw-session-b-token"


@pytest.fixture(autouse=True)
def _csrf_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "csrf_secret", _TEST_SECRET)


# ---------------------------------------------------------------------------
# Token unit tests
# ---------------------------------------------------------------------------


def test_roundtrip_mint_and_validate() -> None:
    token = mint_for_session(_SESSION_A)
    assert validate_csrf_token(session_binding(_SESSION_A), token)
    assert csrf_valid_values(session_token=_SESSION_A, csrf_cookie=token, csrf_header=token)


def test_tampered_token_rejected() -> None:
    token = mint_for_session(_SESSION_A)
    nonce, expiry, mac = token.split(".")
    flipped_mac = mac[:-1] + ("0" if mac[-1] != "0" else "1")
    assert not validate_csrf_token(session_binding(_SESSION_A), f"{nonce}.{expiry}.{flipped_mac}")
    # Extending the expiry breaks the MAC just like any other tampering.
    assert not validate_csrf_token(
        session_binding(_SESSION_A), f"{nonce}.{int(expiry) + 9999}.{mac}"
    )
    assert not validate_csrf_token(session_binding(_SESSION_A), f"othernonce.{expiry}.{mac}")


def test_expired_token_rejected() -> None:
    token = mint_csrf_token(session_binding(_SESSION_A), max_age_seconds=-1)
    assert not validate_csrf_token(session_binding(_SESSION_A), token)
    fresh = mint_csrf_token(session_binding(_SESSION_A), max_age_seconds=60, now=1_000)
    assert validate_csrf_token(session_binding(_SESSION_A), fresh, now=1_030)
    assert not validate_csrf_token(session_binding(_SESSION_A), fresh, now=2_000)


def test_token_bound_to_one_session_only() -> None:
    token = mint_for_session(_SESSION_A)
    assert not validate_csrf_token(session_binding(_SESSION_B), token)
    assert not csrf_valid_values(session_token=_SESSION_B, csrf_cookie=token, csrf_header=token)


def test_header_must_equal_cookie() -> None:
    token = mint_for_session(_SESSION_A)
    other = mint_for_session(_SESSION_A)
    assert not csrf_valid_values(session_token=_SESSION_A, csrf_cookie=token, csrf_header=other)
    assert not csrf_valid_values(session_token=_SESSION_A, csrf_cookie=token, csrf_header=None)
    assert not csrf_valid_values(session_token=_SESSION_A, csrf_cookie=None, csrf_header=token)


def test_malformed_tokens_rejected() -> None:
    binding = session_binding(_SESSION_A)
    for bad in (None, "", "no-dots", "a.b", "a.notanint.c", ".123.abc", "x" * 300):
        assert not validate_csrf_token(binding, bad), bad


def test_missing_secret_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "csrf_secret", "")
    assert not validate_csrf_token(session_binding(_SESSION_A), "a.9999999999.b")
    with pytest.raises(RuntimeError):
        mint_for_session(_SESSION_A)


def test_secret_rotation_invalidates_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    token = mint_for_session(_SESSION_A)
    monkeypatch.setattr(settings, "csrf_secret", "rotated-secret-value")
    assert not validate_csrf_token(session_binding(_SESSION_A), token)


def test_csrf_secret_registered_as_generated_secret() -> None:
    from mcp_gateway.config import Settings
    from mcp_gateway.config_registry import CONFIG_SPECS, SECRET_KEYS

    assert "csrf_secret" in Settings.model_fields
    assert CONFIG_SPECS["csrf_secret"].secret
    assert CONFIG_SPECS["csrf_secret"].default == ""
    assert "csrf_secret" in SECRET_KEYS
    assert any(spec.name == "csrf" and spec.target == "app" for spec in MIDDLEWARE_SPECS)


def test_csrf_cookie_flags_follow_session_posture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = Response()
    set_csrf_cookie(response, _SESSION_A)
    header = response.headers["set-cookie"]
    assert header.startswith("mcp_csrf=")
    assert "Path=/" in header
    assert "SameSite=strict" in header
    assert "HttpOnly" not in header  # SPA must read it (double-submit)
    assert "Secure" not in header  # session_cookie_secure defaults False (LAN HTTP)

    monkeypatch.setattr(settings, "session_cookie_secure", True)
    response = Response()
    set_csrf_cookie(response, _SESSION_A)
    assert "Secure" in response.headers["set-cookie"]


# ---------------------------------------------------------------------------
# Middleware enforcement matrix
# ---------------------------------------------------------------------------


def _make_client() -> TestClient:
    app = FastAPI()
    app.add_middleware(CsrfMiddleware)

    @app.post("/api/admin/mcps")
    async def create_mcp() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/auth/logout")
    async def logout() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/auth/login")
    async def login() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/admin/bootstrap")
    async def bootstrap() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/approvals/7/approve")
    async def approve() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/oauth/token")
    async def oauth_token() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/mcp/{guid}")
    async def mcp_call(guid: str) -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/admin/mcps")
    async def list_mcps() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False)


def _session_client(raw: str = _SESSION_A) -> tuple[TestClient, str]:
    client = _make_client()
    token = mint_for_session(raw)
    client.cookies.set(settings.session_cookie_name, raw)
    client.cookies.set(CSRF_COOKIE, token)
    return client, token


def test_admin_write_without_token_is_403_with_fresh_cookie() -> None:
    client = _make_client()
    client.cookies.set(settings.session_cookie_name, _SESSION_A)
    resp = client.post("/api/admin/mcps", json={})
    assert resp.status_code == 403
    assert resp.json() == {"detail": "csrf_invalid"}
    set_cookie = resp.headers.get("set-cookie", "")
    assert "mcp_csrf=" in set_cookie
    fresh = set_cookie.split("mcp_csrf=", 1)[1].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_SESSION_A), fresh)
    # The refreshed cookie lets the next attempt through the CSRF layer.
    client.cookies.set(CSRF_COOKIE, fresh)
    retry = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: fresh})
    assert retry.status_code == 200


def test_admin_write_with_token_passes() -> None:
    client, token = _session_client()
    resp = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: token})
    assert resp.status_code == 200


def test_admin_write_with_other_sessions_token_is_403() -> None:
    client, _ = _session_client()
    foreign = mint_for_session(_SESSION_B)
    client.cookies.set(CSRF_COOKIE, foreign)
    resp = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: foreign})
    assert resp.status_code == 403
    assert resp.json() == {"detail": "csrf_invalid"}


def test_logout_is_enforced() -> None:
    client = _make_client()
    client.cookies.set(settings.session_cookie_name, _SESSION_A)
    assert client.post("/api/auth/logout").status_code == 403
    client, token = _session_client()
    resp = client.post("/api/auth/logout", headers={CSRF_HEADER: token})
    assert resp.status_code == 200


def test_get_is_exempt_and_mints_missing_cookie() -> None:
    client = _make_client()
    client.cookies.set(settings.session_cookie_name, _SESSION_A)
    resp = client.get("/api/admin/mcps")
    assert resp.status_code == 200
    set_cookie = resp.headers.get("set-cookie", "")
    assert "mcp_csrf=" in set_cookie
    fresh = set_cookie.split("mcp_csrf=", 1)[1].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_SESSION_A), fresh)


def test_session_establishing_endpoints_are_exempt() -> None:
    client = _make_client()
    client.cookies.set(settings.session_cookie_name, _SESSION_A)
    assert client.post("/api/auth/login", json={}).status_code == 200
    assert client.post("/api/admin/bootstrap", json={}).status_code == 200


def test_bearer_and_signed_token_families_unaffected() -> None:
    # No session cookie at all: bearer/protocol callers never trip CSRF.
    client = _make_client()
    assert client.post("/mcp/some-guid", headers={"Authorization": "Bearer k"}).status_code == 200
    assert client.post("/oauth/token", data={}).status_code == 200
    assert client.get("/healthz").status_code == 200
    # Even with an ambient session cookie present, the signed-token
    # approval family authenticates by its HMAC token, not the cookie.
    authed, _ = _session_client()
    assert authed.post("/api/approvals/7/approve?token=x", json={}).status_code == 200
    assert authed.post("/mcp/some-guid").status_code == 200


def test_enforcement_independent_of_secure_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    # SameSite/Secure posture is defense-in-depth only: toggling the
    # Secure flag (the retired SameSite-only exception surface) must not
    # change enforcement either way.
    for secure in (False, True):
        monkeypatch.setattr(settings, "session_cookie_secure", secure)
        client = _make_client()
        client.cookies.set(settings.session_cookie_name, _SESSION_A)
        resp = client.post("/api/admin/mcps", json={})
        assert resp.status_code == 403, secure
        assert resp.json() == {"detail": "csrf_invalid"}
