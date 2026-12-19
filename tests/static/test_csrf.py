"""D6 CSRF: token roundtrip/tamper/expiry/binding + middleware matrix.

Service-free: a mini FastAPI app behind CsrfMiddleware stands in for the
representative route families (admin write, logout, login/bootstrap,
signed-token approvals, OAuth protocol, bearer MCP, probes).

Policy is passed explicitly as an ``AuthRuntime`` (the same object request
paths get from their runtime snapshot); no test patches module settings.
"""

from __future__ import annotations

import httpx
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
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.middleware.csrf import CsrfMiddleware
from mcp_gateway.middleware.registry import MIDDLEWARE_SPECS

_TEST_SECRET = "unit-test-csrf-secret-not-for-production"
_SESSION_A = "raw-session-a-token"
_SESSION_B = "raw-session-b-token"


def _runtime(*, secret: str = _TEST_SECRET, secure: bool = False) -> AuthRuntime:
    return AuthRuntime(csrf_secret=secret, session_cookie_secure=secure)


# ---------------------------------------------------------------------------
# Token unit tests
# ---------------------------------------------------------------------------


def test_roundtrip_mint_and_validate() -> None:
    runtime = _runtime()
    token = mint_for_session(_SESSION_A, runtime)
    assert validate_csrf_token(session_binding(_SESSION_A), token, runtime)
    assert csrf_valid_values(
        runtime=runtime, session_token=_SESSION_A, csrf_cookie=token, csrf_header=token
    )


def test_tampered_token_rejected() -> None:
    runtime = _runtime()
    token = mint_for_session(_SESSION_A, runtime)
    nonce, expiry, mac = token.split(".")
    flipped_mac = mac[:-1] + ("0" if mac[-1] != "0" else "1")
    assert not validate_csrf_token(
        session_binding(_SESSION_A), f"{nonce}.{expiry}.{flipped_mac}", runtime
    )
    # Extending the expiry breaks the MAC just like any other tampering.
    assert not validate_csrf_token(
        session_binding(_SESSION_A), f"{nonce}.{int(expiry) + 9999}.{mac}", runtime
    )
    assert not validate_csrf_token(
        session_binding(_SESSION_A), f"othernonce.{expiry}.{mac}", runtime
    )


def test_expired_token_rejected() -> None:
    runtime = _runtime()
    token = mint_csrf_token(session_binding(_SESSION_A), runtime, max_age_seconds=-1)
    assert not validate_csrf_token(session_binding(_SESSION_A), token, runtime)
    fresh = mint_csrf_token(session_binding(_SESSION_A), runtime, max_age_seconds=60, now=1_000)
    assert validate_csrf_token(session_binding(_SESSION_A), fresh, runtime, now=1_030)
    assert not validate_csrf_token(session_binding(_SESSION_A), fresh, runtime, now=2_000)


def test_token_bound_to_one_session_only() -> None:
    runtime = _runtime()
    token = mint_for_session(_SESSION_A, runtime)
    assert not validate_csrf_token(session_binding(_SESSION_B), token, runtime)
    assert not csrf_valid_values(
        runtime=runtime, session_token=_SESSION_B, csrf_cookie=token, csrf_header=token
    )


def test_header_must_equal_cookie() -> None:
    runtime = _runtime()
    token = mint_for_session(_SESSION_A, runtime)
    other = mint_for_session(_SESSION_A, runtime)
    assert not csrf_valid_values(
        runtime=runtime, session_token=_SESSION_A, csrf_cookie=token, csrf_header=other
    )
    assert not csrf_valid_values(
        runtime=runtime, session_token=_SESSION_A, csrf_cookie=token, csrf_header=None
    )
    assert not csrf_valid_values(
        runtime=runtime, session_token=_SESSION_A, csrf_cookie=None, csrf_header=token
    )


def test_non_ascii_pairs_rejected_without_raising() -> None:
    # hmac.compare_digest raises TypeError on non-ASCII str; the helper
    # must encode first and simply report a mismatch.
    runtime = _runtime()
    assert not csrf_valid_values(
        runtime=runtime, session_token=_SESSION_A, csrf_cookie="tökén", csrf_header="tökén"
    )
    assert not validate_csrf_token(session_binding(_SESSION_A), "nonce.1.tökén", runtime)
    assert not validate_csrf_token(session_binding(_SESSION_A), "x" * 300, runtime)


def test_malformed_tokens_rejected() -> None:
    runtime = _runtime()
    binding = session_binding(_SESSION_A)
    for bad in (None, "", "no-dots", "a.b", "a.notanint.c", ".123.abc", "x" * 300):
        assert not validate_csrf_token(binding, bad, runtime), bad


def test_missing_secret_fails_closed() -> None:
    runtime = _runtime(secret="")
    assert not validate_csrf_token(session_binding(_SESSION_A), "a.9999999999.b", runtime)
    with pytest.raises(RuntimeError):
        mint_for_session(_SESSION_A, runtime)


def test_secret_rotation_invalidates_tokens() -> None:
    token = mint_for_session(_SESSION_A, _runtime())
    rotated = _runtime(secret="rotated-secret-value")
    assert not validate_csrf_token(session_binding(_SESSION_A), token, rotated)


def test_csrf_secret_registered_as_generated_secret() -> None:
    from mcp_gateway.config import Settings
    from mcp_gateway.config_registry import CONFIG_SPECS, SECRET_KEYS

    assert "csrf_secret" in Settings.model_fields
    assert CONFIG_SPECS["csrf_secret"].secret
    assert CONFIG_SPECS["csrf_secret"].default == ""
    assert "csrf_secret" in SECRET_KEYS
    assert any(spec.name == "csrf" and spec.target == "app" for spec in MIDDLEWARE_SPECS)


def test_csrf_cookie_flags_follow_session_posture() -> None:
    response = Response()
    set_csrf_cookie(response, _SESSION_A, _runtime())
    header = response.headers["set-cookie"]
    assert header.startswith("mcp_csrf=")
    assert "Path=/" in header
    assert "SameSite=strict" in header
    assert "HttpOnly" not in header  # SPA must read it (double-submit)
    assert "Secure" not in header  # session_cookie_secure defaults False (LAN HTTP)

    response = Response()
    set_csrf_cookie(response, _SESSION_A, _runtime(secure=True))
    assert "Secure" in response.headers["set-cookie"]


# ---------------------------------------------------------------------------
# Middleware enforcement matrix
# ---------------------------------------------------------------------------


def _make_client(runtime: AuthRuntime) -> TestClient:
    app = FastAPI()
    app.add_middleware(CsrfMiddleware, runtime_provider=lambda: runtime)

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


def _session_client(runtime: AuthRuntime, raw: str = _SESSION_A) -> tuple[TestClient, str]:
    client = _make_client(runtime)
    token = mint_for_session(raw, runtime)
    client.cookies.set(runtime.session_cookie_name, raw)
    client.cookies.set(CSRF_COOKIE, token)
    return client, token


def test_admin_write_without_token_is_403_with_fresh_cookie() -> None:
    runtime = _runtime()
    client = _make_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION_A)
    resp = client.post("/api/admin/mcps", json={})
    assert resp.status_code == 403
    body = resp.json()
    assert body["detail"] == "csrf_invalid"
    assert body["code"] == "csrf_invalid"
    set_cookie = resp.headers.get("set-cookie", "")
    assert "mcp_csrf=" in set_cookie
    fresh = set_cookie.split("mcp_csrf=", 1)[1].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_SESSION_A), fresh, runtime)
    # The refreshed cookie lets the next attempt through the CSRF layer.
    client.cookies.set(CSRF_COOKIE, fresh)
    retry = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: fresh})
    assert retry.status_code == 200


def test_admin_write_with_token_passes() -> None:
    client, token = _session_client(_runtime())
    resp = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: token})
    assert resp.status_code == 200


def test_admin_write_with_other_sessions_token_is_403() -> None:
    runtime = _runtime()
    client, _ = _session_client(runtime)
    foreign = mint_for_session(_SESSION_B, runtime)
    client.cookies.set(CSRF_COOKIE, foreign)
    resp = client.post("/api/admin/mcps", json={}, headers={CSRF_HEADER: foreign})
    assert resp.status_code == 403
    body = resp.json()
    assert body["detail"] == "csrf_invalid"
    assert body["code"] == "csrf_invalid"


def test_logout_is_enforced() -> None:
    runtime = _runtime()
    client = _make_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION_A)
    assert client.post("/api/auth/logout").status_code == 403
    client, token = _session_client(runtime)
    resp = client.post("/api/auth/logout", headers={CSRF_HEADER: token})
    assert resp.status_code == 200


def test_get_is_exempt_and_mints_missing_cookie() -> None:
    runtime = _runtime()
    client = _make_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION_A)
    resp = client.get("/api/admin/mcps")
    assert resp.status_code == 200
    set_cookie = resp.headers.get("set-cookie", "")
    assert "mcp_csrf=" in set_cookie
    fresh = set_cookie.split("mcp_csrf=", 1)[1].split(";", 1)[0]
    assert validate_csrf_token(session_binding(_SESSION_A), fresh, runtime)


def test_session_establishing_endpoints_are_exempt() -> None:
    runtime = _runtime()
    client = _make_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION_A)
    assert client.post("/api/auth/login", json={}).status_code == 200
    assert client.post("/api/admin/bootstrap", json={}).status_code == 200


def test_bearer_and_signed_token_families_unaffected() -> None:
    # No session cookie at all: bearer/protocol callers never trip CSRF.
    client = _make_client(_runtime())
    assert client.post("/mcp/some-guid", headers={"Authorization": "Bearer k"}).status_code == 200
    assert client.post("/oauth/token", data={}).status_code == 200
    assert client.get("/healthz").status_code == 200
    # Even with an ambient session cookie present, the signed-token
    # approval family authenticates by its HMAC token, not the cookie.
    authed, _ = _session_client(_runtime())
    assert authed.post("/api/approvals/7/approve?token=x", json={}).status_code == 200
    assert authed.post("/mcp/some-guid").status_code == 200


def test_enforcement_independent_of_secure_flag() -> None:
    # SameSite/Secure posture is defense-in-depth only: toggling the
    # Secure flag (the retired SameSite-only exception surface) must not
    # change enforcement either way.
    for secure in (False, True):
        runtime = _runtime(secure=secure)
        client = _make_client(runtime)
        client.cookies.set(runtime.session_cookie_name, _SESSION_A)
        resp = client.post("/api/admin/mcps", json={})
        assert resp.status_code == 403, secure
        body = resp.json()
    assert body["detail"] == "csrf_invalid"
    assert body["code"] == "csrf_invalid"


# ---------------------------------------------------------------------------
# E2E TestClient hook (tests/e2e/csrf_hook.py) simulated without a stack:
# httpx bakes the request Cookie header before hooks run, so the helper
# must rewrite the in-flight header and keep the jar duplicate-free.
# ---------------------------------------------------------------------------


def _jar_with_session(runtime: AuthRuntime) -> httpx.Cookies:
    jar = httpx.Cookies()
    jar.set(runtime.session_cookie_name, _SESSION_A, domain="testserver", path="/")
    return jar


def _baked_request(jar: httpx.Cookies, method: str = "POST") -> httpx.Request:
    header = "; ".join(f"{c.name}={c.value}" for c in jar.jar)
    return httpx.Request(method, "http://testserver/api/admin/mcps", headers={"cookie": header})


def _jar_values(jar: httpx.Cookies, name: str) -> list[str]:
    return [c.value for c in jar.jar if c.name == name]


def test_hook_bare_session_first_mutation_reaches_server() -> None:
    from tests.e2e.csrf_hook import attach_csrf_header, cookie_value

    runtime = _runtime()
    jar = _jar_with_session(runtime)
    request = _baked_request(jar)
    attach_csrf_header(
        request,
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    token = request.headers[CSRF_HEADER]
    # The minted pair is in the in-flight Cookie header, not only the jar.
    assert cookie_value(request.headers["cookie"], CSRF_COOKIE) == token
    assert validate_csrf_token(session_binding(_SESSION_A), token, runtime)
    assert _jar_values(jar, CSRF_COOKIE) == [token]


def test_hook_second_mutation_after_response_cookie_no_conflict() -> None:
    from tests.e2e.csrf_hook import attach_csrf_header, cookie_value

    runtime = _runtime()
    jar = _jar_with_session(runtime)
    attach_csrf_header(
        _baked_request(jar),
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    # Simulate the server response Set-Cookie landing in the jar.
    jar.set(CSRF_COOKIE, "response-issued-token", domain="testserver", path="/")
    request = _baked_request(jar)
    attach_csrf_header(
        request,
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    token = request.headers[CSRF_HEADER]
    assert cookie_value(request.headers["cookie"], CSRF_COOKIE) == token
    assert validate_csrf_token(session_binding(_SESSION_A), token, runtime)
    assert _jar_values(jar, CSRF_COOKIE) == [token]


def test_hook_preduplicated_jar_is_cleaned_without_conflict() -> None:
    from tests.e2e.csrf_hook import attach_csrf_header

    runtime = _runtime()
    jar = _jar_with_session(runtime)
    jar.set(CSRF_COOKIE, "stale-empty-domain")
    jar.set(CSRF_COOKIE, "stale-server-token", domain="testserver", path="/")
    assert len(_jar_values(jar, CSRF_COOKIE)) == 2
    request = _baked_request(jar)
    attach_csrf_header(
        request,
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    assert _jar_values(jar, CSRF_COOKIE) == [request.headers[CSRF_HEADER]]


def test_hook_leaves_safe_and_anonymous_requests_untouched() -> None:
    from tests.e2e.csrf_hook import attach_csrf_header

    runtime = _runtime()
    jar = _jar_with_session(runtime)
    get_request = _baked_request(jar, method="GET")
    attach_csrf_header(
        get_request,
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    assert CSRF_HEADER not in get_request.headers

    bare = httpx.Request("POST", "http://testserver/api/auth/login")
    attach_csrf_header(
        bare,
        httpx.Cookies(),
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    assert CSRF_HEADER not in bare.headers

    preset = _baked_request(jar)
    preset.headers[CSRF_HEADER] = "caller-token"
    attach_csrf_header(
        preset,
        jar,
        session_cookie_name=runtime.session_cookie_name,
        mint=lambda raw: mint_for_session(raw, runtime),
    )
    assert preset.headers[CSRF_HEADER] == "caller-token"
