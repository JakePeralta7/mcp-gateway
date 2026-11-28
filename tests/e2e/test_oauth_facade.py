"""The OIDC AS facade must not reflect redirect URIs or skip PKCE."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from starlette.requests import Request

from mcp_gateway.auth.oidc_discovery import OidcDiscoveryDoc
from mcp_gateway.auth.oidc_proxy import (
    authorize_endpoint,
    callback_endpoint,
    dcr_endpoint,
    token_endpoint,
    valid_redirect_uri,
)
from mcp_gateway.security.middleware import RateLimitMiddleware

_REDIRECT = "http://127.0.0.1:19876/callback"
_UPSTREAM_REDIRECT = "https://gateway.example.com/oauth/callback"
_GATEWAY_BASE = "https://gateway.example.com"
_ISSUER = "https://idp.example.com"
_AUTHORIZE_URL = f"{_ISSUER}/authorize"
_TOKEN_URL = f"{_ISSUER}/api/oidc/token"
_CLIENT = "mcp-gateway"
_VERIFIER = "v" * 43
_CHALLENGE = "c" * 43


class _StaticDiscovery:
    """Discovery stub with non-Keycloak endpoint paths."""

    def __init__(self) -> None:
        self.doc = OidcDiscoveryDoc(
            issuer=_ISSUER,
            authorization_endpoint=_AUTHORIZE_URL,
            token_endpoint=_TOKEN_URL,
            jwks_uri=f"{_ISSUER}/.well-known/jwks.json",
            metadata={
                "issuer": _ISSUER,
                "authorization_endpoint": _AUTHORIZE_URL,
                "token_endpoint": _TOKEN_URL,
                "jwks_uri": f"{_ISSUER}/.well-known/jwks.json",
            },
        )

    async def get(self) -> OidcDiscoveryDoc:
        return self.doc


def _request(
    *,
    query: dict[str, str] | None = None,
    json_body: dict | None = None,
    form_body: dict[str, str] | None = None,
    method: str = "GET",
) -> Request:
    if json_body is not None:
        body = json.dumps(json_body).encode()
        content_type = "application/json"
    elif form_body is not None:
        body = urlencode(form_body).encode()
        content_type = "application/x-www-form-urlencoded"
    else:
        body = b""
        content_type = ""

    scope = {
        "type": "http",
        "method": method,
        "path": "/oauth/test",
        "query_string": urlencode(query or {}).encode(),
        "headers": [(b"content-type", content_type.encode())],
        "scheme": "https",
        "server": ("testserver", 443),
    }
    received = False

    async def receive() -> dict:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(scope, receive)


def test_redirect_uri_validation() -> None:
    assert valid_redirect_uri(_REDIRECT, _REDIRECT)
    assert valid_redirect_uri("http://localhost:8000/cb", "http://localhost:8000/cb")
    assert not valid_redirect_uri("http://evil.example.com/cb", "http://evil.example.com/cb")
    assert not valid_redirect_uri(_REDIRECT + "?next=https://evil", _REDIRECT)
    assert not valid_redirect_uri("https://other.example.com/cb", _REDIRECT)
    assert not valid_redirect_uri("", _REDIRECT)


async def test_dcr_never_reflects_client_redirects() -> None:
    handler = dcr_endpoint(_CLIENT, _REDIRECT)

    rejected = await handler(
        _request(method="POST", json_body={"redirect_uris": ["https://evil.example.com/cb"]})
    )
    assert rejected.status_code == 400

    accepted = await handler(
        _request(
            method="POST",
            json_body={
                "client_name": "attacker",
                "redirect_uris": [_REDIRECT],
            },
        )
    )
    assert accepted.status_code == 201
    payload = json.loads(accepted.body)
    assert payload["client_id"] == _CLIENT
    assert payload["redirect_uris"] == [_REDIRECT]
    assert payload["code_challenge_methods_supported"] == ["S256"]


async def test_authorize_requires_exact_redirect_state_and_pkce() -> None:
    handler = authorize_endpoint(
        _ISSUER,
        _CLIENT,
        _REDIRECT,
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
        discovery=_StaticDiscovery(),
    )
    valid = {
        "response_type": "code",
        "redirect_uri": _REDIRECT,
        "state": "browser-state",
        "code_challenge": _CHALLENGE,
        "code_challenge_method": "S256",
    }

    ok = await handler(_request(query=valid))
    assert ok.status_code == 302
    assert ok.headers["location"].startswith(_AUTHORIZE_URL)
    forwarded = parse_qs(urlparse(ok.headers["location"]).query)
    assert forwarded["client_id"] == [_CLIENT]
    assert forwarded["redirect_uri"] == [_UPSTREAM_REDIRECT]
    assert forwarded["state"] == ["browser-state"]
    assert forwarded["code_challenge_method"] == ["S256"]

    for missing in ("redirect_uri", "state", "code_challenge"):
        bad = dict(valid)
        bad.pop(missing)
        assert (await handler(_request(query=bad))).status_code == 400

    wrong_redirect = {**valid, "redirect_uri": "https://evil.example.com/cb"}
    assert (await handler(_request(query=wrong_redirect))).status_code == 400

    wrong_method = {**valid, "code_challenge_method": "plain"}
    assert (await handler(_request(query=wrong_method))).status_code == 400


async def test_token_proxy_rejects_unknown_client_and_missing_pkce() -> None:
    handler = token_endpoint(
        _ISSUER,
        _REDIRECT,
        client_id=_CLIENT,
        client_secret="secret",
        redirect_uri=_REDIRECT,
        ssl_verify=False,
        discovery=_StaticDiscovery(),
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
    )
    base = {
        "grant_type": "authorization_code",
        "code": "code-from-keycloak",
        "redirect_uri": _REDIRECT,
        "code_verifier": _VERIFIER,
    }

    wrong_client = {**base, "client_id": "other-client"}
    assert (
        await handler(_request(method="POST", form_body=wrong_client))
    ).status_code == 401

    missing_verifier = dict(base)
    missing_verifier.pop("code_verifier")
    assert (
        await handler(_request(method="POST", form_body=missing_verifier))
    ).status_code == 400

    wrong_redirect = {**base, "redirect_uri": "https://evil.example.com/cb"}
    assert (
        await handler(_request(method="POST", form_body=wrong_redirect))
    ).status_code == 400


async def test_token_proxy_forwards_valid_pkce_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}

    class _Response:
        content = b'{"access_token":"token"}'
        status_code = 200
        headers = {"content-type": "application/json"}

    class _Client:
        def __init__(self, **kwargs: object) -> None:
            captured["kwargs"] = kwargs

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, content: bytes, headers: dict) -> _Response:
            captured["url"] = url
            captured["content"] = content
            captured["headers"] = headers
            return _Response()

    monkeypatch.setattr("mcp_gateway.auth.oidc_proxy.httpx.AsyncClient", _Client)
    handler = token_endpoint(
        _ISSUER,
        _REDIRECT,
        client_id=_CLIENT,
        client_secret="secret",
        redirect_uri=_REDIRECT,
        ssl_verify=False,
        discovery=_StaticDiscovery(),
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
    )
    resp = await handler(
        _request(
            method="POST",
            form_body={
                "grant_type": "authorization_code",
                "code": "code",
                "redirect_uri": _REDIRECT,
                "code_verifier": _VERIFIER,
                "client_secret": "client-supplied-secret",
            },
        )
    )
    assert resp.status_code == 200
    assert captured["url"] == _TOKEN_URL
    forwarded = parse_qs(captured["content"].decode())
    assert forwarded["client_id"] == [_CLIENT]
    assert forwarded["client_secret"] == ["secret"]
    assert forwarded["code_verifier"] == [_VERIFIER]
    assert forwarded["redirect_uri"] == [_UPSTREAM_REDIRECT]


async def test_as_metadata_rewrites_discovered_document() -> None:
    from mcp_gateway.auth.oidc_proxy import as_metadata_endpoint

    handler = as_metadata_endpoint(
        _ISSUER, "https://gateway.example.com", discovery=_StaticDiscovery()
    )
    resp = await handler(_request())
    assert resp.status_code == 200
    body = json.loads(resp.body)
    assert body["issuer"] == "https://gateway.example.com"
    assert body["authorization_endpoint"] == "https://gateway.example.com/oauth/authorize"
    assert body["token_endpoint"] == "https://gateway.example.com/oauth/token"
    assert body["registration_endpoint"] == "https://gateway.example.com/oauth/register"
    assert body["authorization_response_iss_parameter_supported"] is True


async def test_gateway_callback_rewrites_issuer_to_facade() -> None:
    handler = callback_endpoint(_ISSUER, _REDIRECT, _GATEWAY_BASE)

    ok = await handler(
        _request(
            query={
                "code": "code-from-provider",
                "state": "browser-state",
                "scope": "openid profile email",
                "iss": _ISSUER,
            }
        )
    )
    assert ok.status_code == 302
    assert ok.headers["location"].startswith(f"{_REDIRECT}?")
    forwarded = parse_qs(urlparse(ok.headers["location"]).query)
    assert forwarded["code"] == ["code-from-provider"]
    assert forwarded["state"] == ["browser-state"]
    assert forwarded["iss"] == [_GATEWAY_BASE]

    wrong_issuer = await handler(_request(query={"code": "c", "iss": "https://evil.example"}))
    assert wrong_issuer.status_code == 400

    error = await handler(_request(query={"error": "access_denied", "state": "s"}))
    assert error.status_code == 302
    assert parse_qs(urlparse(error.headers["location"]).query)["error"] == ["access_denied"]


def test_oauth_endpoints_are_rate_limited(app) -> None:
    middleware = [m for m in app.user_middleware if m.cls is RateLimitMiddleware]
    assert middleware
    assert {"/oauth/register", "/oauth/token"} <= set(middleware[0].kwargs["endpoints"])
