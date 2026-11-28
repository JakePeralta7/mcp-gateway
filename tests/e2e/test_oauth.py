"""E2E: JWT validation, PRM endpoint, and OIDC RBAC policy resolution."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc.jwk import KeySet, RSAKey
from joserfc.jwt import encode

from mcp_gateway.auth.oidc_discovery import OidcDiscoveryDoc
from tests.e2e.conftest import bootstrap_and_login, create_workspace

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_RSA_PRIVATE = RSAKey.generate_key(2048)


def _mint_jwt(
    *,
    sub: str = "user-1",
    iss: str = "https://keycloak.test/realms/test",
    aud: str | None = "mcp-gateway",
    exp: int | None = None,
    nbf: int | None = None,
    roles: list[str] | None = None,
    extra: dict | None = None,
    omit: tuple[str, ...] = (),
) -> str:
    """Build a signed JWT with Keycloak-style realm_access.

    ``aud=None`` drops the claim entirely; ``omit`` removes arbitrary claims
    (so fail-closed required-claim checks can be exercised); ``extra`` merges
    over the defaults (e.g. a future ``iat``).
    """
    now = int(time.time())
    claims: dict = {
        "sub": sub,
        "iss": iss,
        "iat": now,
        "exp": exp if exp is not None else now + 3600,
    }
    if aud is not None:
        claims["aud"] = aud
    if nbf is not None:
        claims["nbf"] = nbf
    if roles is not None:
        claims["realm_access"] = {"roles": roles}
    if extra:
        claims.update(extra)
    for claim in omit:
        claims.pop(claim, None)
    return encode({"alg": "RS256", "typ": "JWT"}, claims, _RSA_PRIVATE)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestOidcDiscovery:
    """The issuer discovery document supplies all provider endpoint URLs."""

    _ISSUER = "https://idp.test"
    _DOC = {
        "issuer": _ISSUER,
        "authorization_endpoint": f"{_ISSUER}/authorize",
        "token_endpoint": f"{_ISSUER}/api/oidc/token",
        "jwks_uri": f"{_ISSUER}/.well-known/jwks.json",
    }

    @classmethod
    def _transport(cls, calls: list[str], *, issuer: str | None = None) -> httpx.MockTransport:
        document = dict(cls._DOC)
        if issuer is not None:
            document["issuer"] = issuer

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, json=document)

        return httpx.MockTransport(handler)

    async def test_loads_well_known_document_and_caches(self) -> None:
        from mcp_gateway.auth.oidc_discovery import OidcDiscovery

        calls: list[str] = []
        loader = OidcDiscovery(self._ISSUER)
        loader._http = httpx.AsyncClient(transport=self._transport(calls))
        try:
            first = await loader.get()
            second = await loader.get()
            assert first is second
            assert first.jwks_uri == f"{self._ISSUER}/.well-known/jwks.json"
            assert first.authorization_endpoint == f"{self._ISSUER}/authorize"
            assert first.token_endpoint == f"{self._ISSUER}/api/oidc/token"
            assert calls == [f"{self._ISSUER}/.well-known/openid-configuration"]
        finally:
            await loader.close()

    async def test_rejects_issuer_mismatch(self) -> None:
        from mcp_gateway.auth.oidc_discovery import DiscoveryError, OidcDiscovery

        loader = OidcDiscovery(self._ISSUER)
        loader._http = httpx.AsyncClient(
            transport=self._transport([], issuer="https://evil.test")
        )
        try:
            with pytest.raises(DiscoveryError, match="issuer mismatch"):
                await loader.get()
        finally:
            await loader.close()


class TestJwtValidatorDiscovery:
    """JWT validation fetches JWKS from the discovered URI, not a Keycloak path."""

    _ISSUER = "https://idp.test"
    _JWKS_URL = f"{_ISSUER}/.well-known/jwks.json"

    class _StaticDiscovery:
        def __init__(self, jwks_uri: str) -> None:
            self.jwks_uri = jwks_uri

        async def get(self) -> OidcDiscoveryDoc:
            issuer = TestJwtValidatorDiscovery._ISSUER
            return OidcDiscoveryDoc(
                issuer=issuer,
                authorization_endpoint=f"{issuer}/authorize",
                token_endpoint=f"{issuer}/api/oidc/token",
                jwks_uri=self.jwks_uri,
                metadata={},
            )

    async def test_uses_discovered_jwks_uri(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from mcp_gateway.auth.jwt_validator import JWTValidator

        public = _RSA_PRIVATE.as_dict(is_private=False)
        public.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, json={"keys": [public]})

        original_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs.pop("verify", None)
            return original_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", client_factory)
        validator = JWTValidator(
            issuer_url=self._ISSUER,
            audience="mcp-gateway",
            discovery=self._StaticDiscovery(self._JWKS_URL),
        )
        claims = await validator.validate(_mint_jwt(iss=self._ISSUER))
        assert claims["sub"] == "user-1"
        assert calls == [self._JWKS_URL]
        await validator.close()

    async def test_discovery_failure_is_reported(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError, JWTValidator
        from mcp_gateway.auth.oidc_discovery import DiscoveryError

        class FailingDiscovery:
            async def get(self):
                raise DiscoveryError("boom")

        validator = JWTValidator(
            issuer_url=self._ISSUER,
            audience="mcp-gateway",
            discovery=FailingDiscovery(),
        )
        try:
            with pytest.raises(InvalidTokenError, match="discovery"):
                await validator.validate(_mint_jwt(iss=self._ISSUER))
        finally:
            await validator.close()


class TestProtectedResourceMetadata:
    """RFC 9728 /.well-known/oauth-protected-resource endpoint."""

    def test_prm_returns_404_when_oauth2_disabled(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        resp = client.get("/.well-known/oauth-protected-resource")
        assert resp.status_code == 404

    def test_prm_structure_when_oauth2_enabled(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        # The conftest app always uses api_key mode, so we test the
        # metadata builder directly instead.
        from mcp_gateway.auth.oauth_metadata import protected_resource_metadata

        doc = protected_resource_metadata(
            resource_url="http://localhost:8000/mcp",
            authorization_servers=["https://kc.test/realms/r"],
            scopes_supported=["tools"],
        )
        assert doc["resource"] == "http://localhost:8000/mcp"
        assert doc["authorization_servers"] == ["https://kc.test/realms/r"]
        assert "tools" in doc["scopes_supported"]
        assert doc["bearer_methods_supported"] == ["header"]


class TestJWTValidator:
    """Fail-closed claim validation (RFC 8725) for the resource-server JWT path."""

    @staticmethod
    def _validator(audience: str = "mcp-gateway"):
        """Validator with the JWKS pre-populated so no network is needed."""
        from mcp_gateway.auth.jwt_validator import JWTValidator

        validator = JWTValidator(
            issuer_url="https://keycloak.test/realms/test", audience=audience
        )
        public = _RSA_PRIVATE.as_dict(is_private=False)
        public.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
        validator._jwks = KeySet.import_key_set({"keys": [public]})
        validator._jwks_fetched_at = time.monotonic()
        return validator

    @staticmethod
    def _validate(validator, token: str) -> dict:
        try:
            return asyncio.run(validator.validate(token))
        finally:
            asyncio.run(validator.close())

    def test_instantiation(self) -> None:
        from mcp_gateway.auth.jwt_validator import JWTValidator

        validator = JWTValidator.__new__(JWTValidator)
        validator.issuer_url = "https://keycloak.test/realms/test"
        validator.audience = "mcp-gateway"
        assert validator.issuer_url == "https://keycloak.test/realms/test"

    def test_valid_token_returns_claims(self) -> None:
        claims = self._validate(self._validator(), _mint_jwt(roles=["admin"]))
        assert claims["sub"] == "user-1"
        assert claims["realm_access"]["roles"] == ["admin"]

    def test_missing_aud_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(aud=None)
        with pytest.raises(InvalidTokenError, match="audience"):
            self._validate(self._validator(), token)

    def test_wrong_aud_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(aud="some-other-service")
        with pytest.raises(InvalidTokenError, match="audience"):
            self._validate(self._validator(), token)

    def test_missing_exp_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(omit=("exp",))
        with pytest.raises(InvalidTokenError, match="expiration"):
            self._validate(self._validator(), token)

    def test_expired_token_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(exp=int(time.time()) - 3600)
        with pytest.raises(InvalidTokenError):
            self._validate(self._validator(), token)

    def test_missing_sub_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(omit=("sub",))
        with pytest.raises(InvalidTokenError, match="subject"):
            self._validate(self._validator(), token)

    def test_wrong_issuer_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(iss="https://evil.test/realms/test")
        with pytest.raises(InvalidTokenError, match="issuer"):
            self._validate(self._validator(), token)

    def test_future_nbf_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(nbf=int(time.time()) + 3600)
        with pytest.raises(InvalidTokenError, match="not yet valid"):
            self._validate(self._validator(), token)

    def test_future_iat_is_rejected(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(extra={"iat": int(time.time()) + 3600})
        with pytest.raises(InvalidTokenError, match="future"):
            self._validate(self._validator(), token)

    def test_unconfigured_audience_rejects_everything(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        with pytest.raises(InvalidTokenError, match="No audience configured"):
            self._validate(self._validator(audience=""), _mint_jwt())


class TestAgentOidcSubject:
    """Admin API agents support auth_type and guid."""

    def test_create_agent_with_oidc_auth_type(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        ws = create_workspace(client, "oidc-ws")
        resp = client.post(
            "/api/admin/agents",
            json={
                "name": "oidc-agent",
                "workspace_id": ws["id"],
                "auth_type": "oidc",
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["auth_type"] == "oidc"
        assert data["guid"] is not None  # GUID auto-generated

    def test_update_agent_auth_type(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        ws = create_workspace(client, "oidc-upd-ws")
        resp = client.post(
            "/api/admin/agents",
            json={
                "name": "oidc-upd-agent",
                "workspace_id": ws["id"],
            },
        )
        assert resp.status_code == 201, resp.text
        agent = resp.json()

        resp = client.put(
            f"/api/admin/agents/{agent['id']}",
            json={
                "name": "oidc-upd-agent",
                "workspace_id": ws["id"],
                "auth_type": "oidc",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["auth_type"] == "oidc"


class TestOIDCCallbackState:
    """The OIDC callback must be bound to the browser that started the flow.

    State/nonce checks happen *before* any code exchange, so these tests
    never reach the network (the issuer is pointed at a closed local port
    only as a belt-and-braces guard).
    """

    @staticmethod
    def _cookie(state: str = "expected-state") -> str:
        return json.dumps(
            {"verifier": "pkce-verifier", "state": state, "nonce": "expected-nonce"}
        )

    def test_missing_code_is_rejected(self, client: TestClient) -> None:
        resp = client.get("/api/auth/oidc/callback", params={"state": "x"})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Missing authorization code"

    def test_missing_state_cookie_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        resp = client.get(
            "/api/auth/oidc/callback", params={"code": "abc", "state": "x"}
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Missing OIDC state cookie"

    def test_garbage_state_cookie_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", "not-json")
        resp = client.get(
            "/api/auth/oidc/callback", params={"code": "abc", "state": "x"}
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Invalid OIDC state cookie"

    def test_state_mismatch_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", self._cookie())
        resp = client.get(
            "/api/auth/oidc/callback",
            params={"code": "abc", "state": "attacker-state"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Invalid OIDC state parameter"

    def test_matching_state_proceeds_to_token_exchange(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Positive control: a matching state passes the CSRF check and the
        flow continues into validated discovery (unreachable) -> 502."""
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", self._cookie())
        resp = client.get(
            "/api/auth/oidc/callback",
            params={"code": "abc", "state": "expected-state"},
        )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "OIDC discovery failed"


class TestMCPAuthMiddleware:
    """Middleware behavior for both auth modes."""

    def test_no_bearer_token_returns_401_with_prm(self, client: TestClient) -> None:
        """Even in api_key mode, a missing token should 401 with WWW-Authenticate."""
        bootstrap_and_login(client)
        resp = client.post(
            "/mcp/00000000-0000-0000-0000-000000000000",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert resp.status_code == 401
        assert "WWW-Authenticate" in resp.headers

    def test_invalid_bearer_token_returns_401(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        resp = client.post(
            "/mcp/00000000-0000-0000-0000-000000000000",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Authorization": "Bearer totally-invalid"},
        )
        assert resp.status_code == 401
