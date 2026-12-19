"""E2E: human OIDC login groups gate (T71, DP4).

Drives the REAL callback HTTP flow (TestClient) with locally signed
RS256 id_tokens validated by the real JWKS validator against a local
RSA keypair; only the issuer HTTP legs (discovery/token/userinfo/JWKS
fetch) are faked at the transport seam, following the repository's
existing OIDC test patterns. No network, no wall-clock sleeps.
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc.jwk import RSAKey
from joserfc.jwt import encode

from tests.e2e.conftest import bootstrap_and_login

_ISSUER = "https://issuer.test"
_CLIENT_ID = "gateway-client"
_JWKS_URL = f"{_ISSUER}/jwks"
_ALLOWED = "operators"
_OTHER = "observers"
_USERNAME = "gate-user"
_SUB = "gate-user-sub"
_STATE = "expected-state"
_NONCE = "expected-nonce"
_GENERIC_DETAIL = "OIDC login failed"

_KEY = RSAKey.generate_key(2048)


def _public_jwk() -> dict[str, Any]:
    public = _KEY.as_dict(is_private=False)
    public.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
    return public


def _mint(extra: dict[str, Any] | None = None, omit: tuple[str, ...] = ()) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": _SUB,
        "iss": _ISSUER,
        "aud": _CLIENT_ID,
        "iat": now,
        "exp": now + 3600,
        "nonce": _NONCE,
        "preferred_username": _USERNAME,
        "name": "Gate User",
        "email": "gate-user@example.test",
    }
    if extra:
        claims.update(extra)
    for key in omit:
        claims.pop(key, None)
    return encode({"alg": "RS256", "typ": "JWT", "kid": "test-key"}, claims, _KEY)


def _install_issuer(
    monkeypatch: pytest.MonkeyPatch,
    runtime_config,
    *,
    id_extra: dict[str, Any] | None = None,
    id_omit: tuple[str, ...] = (),
    userinfo_extra: dict[str, Any] | None = None,
    allowed: tuple[str, ...] = (_ALLOWED,),
    claim_name: str = "groups",
) -> None:
    from mcp_gateway.auth import oidc_auth

    runtime_config(
        oidc_issuer_url=_ISSUER,
        oidc_client_id=_CLIENT_ID,
        oidc_redirect_uri="http://testserver/api/auth/oidc/callback",
        oidc_allowed_groups=list(allowed),
        oidc_role_claim=claim_name,
        secrets={"oidc_client_secret": "test-client-secret"},
    )

    discovery = {
        "issuer": _ISSUER,
        "authorization_endpoint": f"{_ISSUER}/authorize",
        "token_endpoint": f"{_ISSUER}/token",
        "userinfo_endpoint": f"{_ISSUER}/userinfo",
        "jwks_uri": _JWKS_URL,
    }
    id_token = _mint(id_extra, id_omit)
    userinfo: dict[str, Any] = {"sub": _SUB, "preferred_username": _USERNAME}
    if userinfo_extra:
        userinfo.update(userinfo_extra)

    async def _discovery(issuer: str, ssl_verify: bool | str | None = None) -> dict:
        return discovery

    async def _exchange(code, verifier, discovery_doc, **kwargs) -> dict:
        return {"access_token": "access-token", "id_token": id_token}

    async def _userinfo(endpoint, access_token, **kwargs) -> dict:
        return userinfo

    async def _jwks_get(self, url, *args, **kwargs) -> httpx.Response:
        assert str(url) == _JWKS_URL
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"keys": [_public_jwk()]},
        )

    monkeypatch.setattr(oidc_auth, "_fetch_discovery", _discovery)
    monkeypatch.setattr(oidc_auth, "_exchange_code", _exchange)
    monkeypatch.setattr(oidc_auth, "_fetch_userinfo", _userinfo)
    monkeypatch.setattr(httpx.AsyncClient, "get", _jwks_get)


def _callback(client: TestClient) -> httpx.Response:
    client.cookies.set(
        "oidc_state",
        json.dumps({"verifier": "verifier", "state": _STATE, "nonce": _NONCE}),
    )
    return client.get(
        "/api/auth/oidc/callback",
        params={"code": "code", "state": _STATE},
        follow_redirects=False,
    )


def _admin_usernames(client: TestClient) -> list[str]:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/users")
    assert resp.status_code == 200, resp.text
    return [user["username"] for user in resp.json()]


def _assert_gate_rejected(resp: httpx.Response, client: TestClient) -> None:
    from mcp_gateway.auth.runtime import AuthRuntime

    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == _GENERIC_DETAIL
    assert resp.cookies.get(AuthRuntime().session_cookie_name) is None


def test_member_is_provisioned_and_logged_in(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_OTHER, _ALLOWED]})
    resp = _callback(client)
    assert resp.status_code == 302, resp.text
    assert resp.headers["Location"] == "/"
    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["username"] == _USERNAME


@pytest.mark.parametrize(
    "claim_value",
    [[_OTHER, _ALLOWED], f"{_OTHER} {_ALLOWED}", _ALLOWED],
    ids=["list", "space-delimited", "bare-string"],
)
def test_member_claim_shapes_pass(
    client: TestClient, monkeypatch, claim_value, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": claim_value})
    assert _callback(client).status_code == 302


def test_non_member_rejected_no_user_no_session(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_OTHER]})
    resp = _callback(client)
    _assert_gate_rejected(resp, client)
    assert client.get("/api/me").status_code == 401
    assert _USERNAME not in _admin_usernames(client)


def test_missing_groups_claim_rejected(client: TestClient, monkeypatch, runtime_config) -> None:
    _install_issuer(monkeypatch, runtime_config)
    resp = _callback(client)
    _assert_gate_rejected(resp, client)
    assert _USERNAME not in _admin_usernames(client)


@pytest.mark.parametrize(
    "claim_value",
    [123, {"name": _ALLOWED}, [_ALLOWED, 7], True],
    ids=["int", "object", "list-with-int", "bool"],
)
def test_malformed_groups_claim_rejected(
    client: TestClient, monkeypatch, claim_value, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": claim_value})
    _assert_gate_rejected(_callback(client), client)


def test_other_claims_cannot_substitute_for_membership(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(
        monkeypatch,
        runtime_config,
        id_extra={
            "email": _ALLOWED,
            "name": _ALLOWED,
            "preferred_username": _USERNAME,
            "role": _ALLOWED,
            "roles": [_ALLOWED],
            "realm_access": {"roles": [_ALLOWED]},
        },
    )
    _assert_gate_rejected(_callback(client), client)


def test_disabled_existing_user_denied_even_with_group(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_ALLOWED]})
    assert _callback(client).status_code == 302
    user_id = client.get("/api/me").json()["id"]
    assert client.post("/api/auth/logout").status_code == 204

    bootstrap_and_login(client)
    disabled = client.patch(f"/api/admin/users/{user_id}", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text

    resp = _callback(client)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == "User account is disabled"


def test_unconfigured_gate_fails_closed_on_authorize(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_ALLOWED]}, allowed=())
    resp = client.get("/api/auth/oidc/authorize", follow_redirects=False)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == _GENERIC_DETAIL
    assert "issuer.test" not in resp.headers.get("Location", "")


def test_unconfigured_gate_fails_closed_on_callback(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_ALLOWED]}, allowed=())
    resp = _callback(client)
    _assert_gate_rejected(resp, client)
    assert _USERNAME not in _admin_usernames(client)


def test_authorize_url_requests_groups_scope(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(monkeypatch, runtime_config, id_extra={"groups": [_ALLOWED]})
    resp = client.get("/api/auth/oidc/authorize", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    query = parse_qs(urlparse(resp.headers["Location"]).query)
    scopes = query["scope"][0].split()
    assert scopes == ["openid", "profile", "email", "groups"]
    assert query["code_challenge_method"] == ["S256"]


def test_custom_claim_name_governs_the_gate(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(
        monkeypatch,
        runtime_config,
        id_extra={"department": [_ALLOWED], "groups": [_OTHER]},
        claim_name="department",
    )
    assert _callback(client).status_code == 302


def test_groups_claim_alone_does_not_satisfy_custom_claim_name(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    _install_issuer(
        monkeypatch,
        runtime_config,
        id_extra={"department": [_OTHER], "groups": [_ALLOWED]},
        claim_name="department",
    )
    _assert_gate_rejected(_callback(client), client)


def test_userinfo_groups_alone_do_not_satisfy_gate(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    # Omission smuggling: the validated id_token omits the claim while the
    # unsigned userinfo carries the allowed group. The gate reads validated
    # id_token claims only, so this rejects with no user row and no session.
    _install_issuer(monkeypatch, runtime_config, userinfo_extra={"groups": [_ALLOWED]})
    resp = _callback(client)
    _assert_gate_rejected(resp, client)
    assert _USERNAME not in _admin_usernames(client)


def test_id_token_groups_govern_regardless_of_userinfo(
    client: TestClient, monkeypatch, runtime_config
) -> None:
    # id_token groups=[other] rejects even though userinfo claims membership:
    # under id_token-only gating the userinfo half is simply not consulted.
    _install_issuer(
        monkeypatch,
        runtime_config,
        id_extra={"groups": [_OTHER]},
        userinfo_extra={"groups": [_ALLOWED]},
    )
    _assert_gate_rejected(_callback(client), client)
