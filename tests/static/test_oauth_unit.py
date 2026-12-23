"""Service-free OAuth unit tests: JWT validation, discovery, AS facade handlers.

Relocated from tests/e2e/test_oauth.py (validator/discovery layer) and
tests/e2e/test_oauth_facade.py (handler tests). The single _StaticDiscovery
stub below serves both groups.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest
from joserfc.jwk import KeySet, OctKey, RSAKey
from joserfc.jwt import encode
from starlette.requests import Request

from mcp_gateway.auth.oidc_discovery import OidcDiscoveryDoc
from mcp_gateway.auth.oidc_proxy import (
    authorize_endpoint,
    callback_endpoint,
    dcr_endpoint,
    token_endpoint,
    valid_redirect_uri,
)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_RSA_PRIVATE = RSAKey.generate_key(2048)
_RSA_PRIVATE_ROTATED = RSAKey.generate_key(2048)

_FACADE_ISSUER = "https://idp.example.com"


class _StaticDiscovery:
    """Discovery stub with non-Keycloak endpoint paths (validator + facade)."""

    def __init__(
        self,
        *,
        issuer: str = _FACADE_ISSUER,
        jwks_uri: str | None = None,
    ) -> None:
        resolved_jwks = jwks_uri or f"{issuer}/.well-known/jwks.json"
        self.doc = OidcDiscoveryDoc(
            issuer=issuer,
            authorization_endpoint=f"{issuer}/authorize",
            token_endpoint=f"{issuer}/api/oidc/token",
            jwks_uri=resolved_jwks,
            metadata={
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/authorize",
                "token_endpoint": f"{issuer}/api/oidc/token",
                "jwks_uri": resolved_jwks,
            },
        )

    async def get(self) -> OidcDiscoveryDoc:
        return self.doc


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
    kid: str | None = None,
    key=None,
) -> str:
    """Build a signed JWT with Keycloak-style realm_access.

    ``aud=None`` drops the claim entirely; ``omit`` removes arbitrary claims
    (so fail-closed required-claim checks can be exercised); ``extra`` merges
    over the defaults (e.g. a future ``iat``); ``kid``/``key`` select the
    signing key for rotation tests.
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
    header: dict = {"alg": "RS256", "typ": "JWT"}
    if kid is not None:
        header["kid"] = kid
    return encode(header, claims, key if key is not None else _RSA_PRIVATE)


# ---------------------------------------------------------------------------
# Discovery loading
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

    async def test_loads_well_known_document_and_caches(self) -> None:
        from mcp_gateway.auth.oidc_discovery import OidcDiscovery

        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, json=self._DOC)

        loader = OidcDiscovery(self._ISSUER)
        loader._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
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


class TestJwtValidatorDiscovery:
    """JWT validation fetches JWKS from the discovered URI, not a Keycloak path."""

    _ISSUER = "https://idp.test"
    _JWKS_URL = f"{_ISSUER}/.well-known/jwks.json"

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
            discovery=_StaticDiscovery(issuer=self._ISSUER, jwks_uri=self._JWKS_URL),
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

    async def test_malformed_jwks_json_is_invalid_token_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GT4: a non-JSON JWKS body raises InvalidTokenError, not raw ValueError.

        The OIDC callback catches only InvalidTokenError (mapping it to 502);
        a raw ``json.JSONDecodeError`` escaping ``resp.json()`` would 500.
        """
        from mcp_gateway.auth.jwt_validator import InvalidTokenError, JWTValidator

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"{not json")

        original_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs.pop("verify", None)
            return original_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", client_factory)
        validator = JWTValidator(
            issuer_url=self._ISSUER,
            audience="mcp-gateway",
            discovery=_StaticDiscovery(issuer=self._ISSUER, jwks_uri=self._JWKS_URL),
        )
        try:
            with pytest.raises(InvalidTokenError, match="JWKS"):
                await validator.validate(_mint_jwt(iss=self._ISSUER))
        finally:
            await validator.close()


def _public_jwk(key, kid: str) -> dict:
    public = key.as_dict(is_private=False)
    public.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return public


def _b64u_json(obj: dict) -> str:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class TestJwtValidatorKeyRotation:
    """Unknown-kid / bad-signature tokens trigger one rate-limited JWKS refetch."""

    _ISSUER = "https://idp.test"
    _JWKS_URL = f"{_ISSUER}/.well-known/jwks.json"

    def _rotating_validator(self, monkeypatch: pytest.MonkeyPatch):
        """Validator whose JWKS endpoint serves ``served['keys']`` (mutable)."""
        from mcp_gateway.auth.jwt_validator import JWTValidator

        served: dict[str, list[dict]] = {"keys": [_public_jwk(_RSA_PRIVATE, "key-old")]}
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(200, json=served)

        original_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs.pop("verify", None)
            return original_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", client_factory)
        validator = JWTValidator(
            issuer_url=self._ISSUER,
            audience="mcp-gateway",
            discovery=_StaticDiscovery(issuer=self._ISSUER, jwks_uri=self._JWKS_URL),
        )
        return validator, served, calls

    async def test_refetches_on_unknown_kid_after_rotation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        validator, served, calls = self._rotating_validator(monkeypatch)
        try:
            old_token = _mint_jwt(iss=self._ISSUER, kid="key-old")
            assert (await validator.validate(old_token))["sub"] == "user-1"
            assert calls == [self._JWKS_URL]

            # Issuer rotates: the old key disappears, a new kid appears.
            served["keys"] = [_public_jwk(_RSA_PRIVATE_ROTATED, "key-new")]
            new_token = _mint_jwt(iss=self._ISSUER, kid="key-new", key=_RSA_PRIVATE_ROTATED)
            assert (await validator.validate(new_token))["sub"] == "user-1"
            assert calls == [self._JWKS_URL, self._JWKS_URL]
        finally:
            await validator.close()

    async def test_refetches_on_signature_failure_after_rotation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        validator, served, calls = self._rotating_validator(monkeypatch)
        try:
            assert (await validator.validate(_mint_jwt(iss=self._ISSUER, kid="key-old")))[
                "sub"
            ] == "user-1"
            assert len(calls) == 1

            # Same kid, new key material: signature fails against the cache.
            served["keys"] = [_public_jwk(_RSA_PRIVATE_ROTATED, "key-old")]
            rotated = _mint_jwt(iss=self._ISSUER, kid="key-old", key=_RSA_PRIVATE_ROTATED)
            assert (await validator.validate(rotated))["sub"] == "user-1"
            assert len(calls) == 2
        finally:
            await validator.close()

    async def test_unknown_kid_spray_causes_at_most_one_refetch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        validator, _served, calls = self._rotating_validator(monkeypatch)
        try:
            await validator.validate(_mint_jwt(iss=self._ISSUER, kid="key-old"))
            assert len(calls) == 1

            for index in range(5):
                sprayed = _mint_jwt(
                    iss=self._ISSUER, kid=f"unknown-{index}", key=_RSA_PRIVATE_ROTATED
                )
                with pytest.raises(InvalidTokenError):
                    await validator.validate(sprayed)
            # Initial fetch + at most one rate-limited refetch in the window.
            assert len(calls) == 2

            # The cached keys still validate known-good tokens afterwards.
            assert (await validator.validate(_mint_jwt(iss=self._ISSUER, kid="key-old")))[
                "sub"
            ] == "user-1"
            assert len(calls) == 2
        finally:
            await validator.close()

    async def test_concurrent_unknown_kid_is_single_flight(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        validator, served, calls = self._rotating_validator(monkeypatch)
        try:
            await validator.validate(_mint_jwt(iss=self._ISSUER, kid="key-old"))
            assert len(calls) == 1

            served["keys"] = [_public_jwk(_RSA_PRIVATE_ROTATED, "key-new")]
            new_token = _mint_jwt(iss=self._ISSUER, kid="key-new", key=_RSA_PRIVATE_ROTATED)
            results = await asyncio.gather(*(validator.validate(new_token) for _ in range(10)))
            assert [claims["sub"] for claims in results] == ["user-1"] * 10
            # One shared refetch, not ten.
            assert len(calls) == 2
        finally:
            await validator.close()

    async def test_cache_control_max_age_shortens_effective_ttl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.auth.jwt_validator import JWTValidator

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"keys": [_public_jwk(_RSA_PRIVATE, "key-old")]},
                headers={"Cache-Control": "public, max-age=120"},
            )

        original_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs.pop("verify", None)
            return original_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", client_factory)
        validator = JWTValidator(
            issuer_url=self._ISSUER,
            audience="mcp-gateway",
            discovery=_StaticDiscovery(issuer=self._ISSUER, jwks_uri=self._JWKS_URL),
        )
        try:
            await validator.validate(_mint_jwt(iss=self._ISSUER, kid="key-old"))
            assert validator._jwks_effective_ttl == 120
        finally:
            await validator.close()


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("max-age=3600", 3600),
        ("public, max-age=60", 60),
        ('max-age="300"', 300),
        ("Max-Age=45", 45),
        ("no-cache", None),
        ("max-age=abc", None),
        ("max-age=-5", 0),
        ("", None),
    ],
)
def test_cache_control_max_age_parsing(header: str, expected: int | None) -> None:
    from mcp_gateway.auth.jwt_validator import _cache_control_max_age

    assert _cache_control_max_age(httpx.Headers({"Cache-Control": header})) == expected


class TestJWTValidator:
    """Fail-closed claim validation (RFC 8725) for the resource-server JWT path."""

    @staticmethod
    def _validator(audience: str | tuple[str, ...] = "mcp-gateway"):
        """Validator with the JWKS pre-populated so no network is needed."""
        from mcp_gateway.auth.jwt_validator import JWTValidator

        validator = JWTValidator(issuer_url="https://keycloak.test/realms/test", audience=audience)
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

    def test_valid_token_returns_claims(self) -> None:
        claims = self._validate(self._validator(), _mint_jwt(roles=["admin"]))
        assert claims["sub"] == "user-1"
        assert claims["realm_access"]["roles"] == ["admin"]

    # -- GT4 alg-confusion regression pins -----------------------------------
    # Reviewer probes (2026-12-13): valid RS256 accepted; alg=none, HS256
    # confusion and tampered payloads all rejected. There is no explicit alg
    # allowlist in the validator — rejection is joserfc's behaviour against
    # the RSA KeySet, with signature failures going through the rate-limited
    # JWKS refetch — so these tests pin that behaviour against regression.
    # They use a mock-transport validator (discovered JWKS URI) so the
    # refetch path stays offline and serves the same key.

    _ALG_ISSUER = "https://idp.test"

    @staticmethod
    def _networked_validator(monkeypatch: pytest.MonkeyPatch):
        from mcp_gateway.auth.jwt_validator import JWTValidator

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"keys": [_public_jwk(_RSA_PRIVATE, "test-key")]})

        original_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs.pop("verify", None)
            return original_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "AsyncClient", client_factory)
        return JWTValidator(
            issuer_url="https://idp.test",
            audience="mcp-gateway",
            discovery=_StaticDiscovery(
                issuer="https://idp.test",
                jwks_uri="https://idp.test/.well-known/jwks.json",
            ),
        )

    def _alg_claims(self) -> dict:
        now = int(time.time())
        return {
            "sub": "user-1",
            "iss": self._ALG_ISSUER,
            "aud": "mcp-gateway",
            "exp": now + 3600,
            "iat": now,
        }

    def test_valid_rs256_token_is_accepted_via_jwks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        claims = self._validate(
            self._networked_validator(monkeypatch),
            _mint_jwt(iss=self._ALG_ISSUER, kid="test-key"),
        )
        assert claims["sub"] == "user-1"

    def test_alg_none_token_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = (
            _b64u_json({"alg": "none", "typ": "JWT"}) + "." + _b64u_json(self._alg_claims()) + "."
        )
        with pytest.raises(InvalidTokenError):
            self._validate(self._networked_validator(monkeypatch), token)

    def test_hs256_confusion_token_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        # Classic RS256->HS256 confusion: HMAC keyed with the RSA public JWK.
        public_bytes = json.dumps(
            _public_jwk(_RSA_PRIVATE, "test-key"), sort_keys=True, separators=(",", ":")
        ).encode()
        token = encode(
            {"alg": "HS256", "typ": "JWT", "kid": "test-key"},
            self._alg_claims(),
            OctKey.import_key(public_bytes),
        )
        with pytest.raises(InvalidTokenError):
            self._validate(self._networked_validator(monkeypatch), token)

    def test_tampered_payload_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        valid = _mint_jwt(iss=self._ALG_ISSUER, kid="test-key")
        header, _payload, signature = valid.split(".")
        tampered_claims = {**self._alg_claims(), "sub": "attacker-admin"}
        token = f"{header}.{_b64u_json(tampered_claims)}.{signature}"
        with pytest.raises(InvalidTokenError):
            self._validate(self._networked_validator(monkeypatch), token)

    @pytest.mark.parametrize("aud", [None, "some-other-service"])
    def test_audience_is_rejected(self, aud: str | None) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        token = _mint_jwt(aud=aud)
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

    def test_either_accepted_audience_validates(self) -> None:
        """AS-facade mode accepts oidc_audience and the pre-registered client id."""
        validator = self._validator(audience=("mcp-gateway", "gateway-client"))
        assert self._validate(validator, _mint_jwt(aud="mcp-gateway"))["sub"] == "user-1"
        validator = self._validator(audience=("mcp-gateway", "gateway-client"))
        assert self._validate(validator, _mint_jwt(aud="gateway-client"))["sub"] == "user-1"

    def test_audience_mismatch_carries_specific_reason(self) -> None:
        from mcp_gateway.auth.jwt_validator import InvalidTokenError

        validator = self._validator(audience=("mcp-gateway", "gateway-client"))
        with pytest.raises(InvalidTokenError) as info:
            self._validate(validator, _mint_jwt(aud="other-api"))
        assert info.value.reason == "audience_mismatch"


# ---------------------------------------------------------------------------
# AS facade handlers
# ---------------------------------------------------------------------------

_REDIRECT = "http://127.0.0.1:19876/callback"
_UPSTREAM_REDIRECT = "https://gateway.example.com/oauth/callback"
_GATEWAY_BASE = "https://gateway.example.com"
_AUTHORIZE_URL = f"{_FACADE_ISSUER}/authorize"
_TOKEN_URL = f"{_FACADE_ISSUER}/api/oidc/token"
_CLIENT = "mcp-gateway"
_VERIFIER = "v" * 43
_CHALLENGE = "c" * 43


def _request(
    *,
    query: dict[str, str | list[str]] | None = None,
    json_body: dict | None = None,
    form_body: dict[str, str | list[str]] | None = None,
    method: str = "GET",
) -> Request:
    if json_body is not None:
        body = json.dumps(json_body).encode()
        content_type = "application/json"
    elif form_body is not None:
        body = urlencode(form_body, doseq=True).encode()
        content_type = "application/x-www-form-urlencoded"
    else:
        body = b""
        content_type = ""

    scope = {
        "type": "http",
        "method": method,
        "path": "/oauth/test",
        "query_string": urlencode(query or {}, doseq=True).encode(),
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
    from mcp_gateway.auth.resource_binding import ResourcePolicy

    handler = authorize_endpoint(
        _FACADE_ISSUER,
        _CLIENT,
        _REDIRECT,
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
        resource_policy=ResourcePolicy(_GATEWAY_BASE),
        discovery=_StaticDiscovery(),
    )
    valid = {
        "response_type": "code",
        "redirect_uri": _REDIRECT,
        "state": "browser-state",
        "code_challenge": _CHALLENGE,
        "code_challenge_method": "S256",
    }

    ok = await handler(
        _request(
            query={
                **valid,
                "nonce": "client-nonce",
                "resource": "https://gateway.example.com/mcp",
            }
        )
    )
    assert ok.status_code == 302
    assert ok.headers["location"].startswith(_AUTHORIZE_URL)
    forwarded = parse_qs(urlparse(ok.headers["location"]).query)
    assert forwarded["client_id"] == [_CLIENT]
    assert forwarded["redirect_uri"] == [_UPSTREAM_REDIRECT]
    assert forwarded["state"] == ["browser-state"]
    assert forwarded["code_challenge_method"] == ["S256"]
    assert forwarded["nonce"] == ["client-nonce"]
    # RFC 8707 resource targets the gateway resource and must not reach the
    # upstream OIDC provider (e.g. Pocket ID rejects it as invalid).
    assert "resource" not in forwarded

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
        _FACADE_ISSUER,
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
    assert (await handler(_request(method="POST", form_body=wrong_client))).status_code == 401

    missing_verifier = dict(base)
    missing_verifier.pop("code_verifier")
    assert (await handler(_request(method="POST", form_body=missing_verifier))).status_code == 400

    wrong_redirect = {**base, "redirect_uri": "https://evil.example.com/cb"}
    assert (await handler(_request(method="POST", form_body=wrong_redirect))).status_code == 400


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
        _FACADE_ISSUER,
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
                "resource": "https://gateway.example.com/mcp",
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
    assert "resource" not in forwarded


async def test_as_metadata_rewrites_discovered_document() -> None:
    from mcp_gateway.auth.oidc_proxy import as_metadata_endpoint

    handler = as_metadata_endpoint(
        _FACADE_ISSUER, "https://gateway.example.com", discovery=_StaticDiscovery()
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
    handler = callback_endpoint(_FACADE_ISSUER, _REDIRECT, _GATEWAY_BASE)

    ok = await handler(
        _request(
            query={
                "code": "code-from-provider",
                "state": "browser-state",
                "scope": "openid profile email",
                "iss": _FACADE_ISSUER,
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


# ---------------------------------------------------------------------------
# RFC 8707 resource validation at the facade
# ---------------------------------------------------------------------------

_AGENT_RESOURCE = f"{_GATEWAY_BASE}/mcp/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _authorize_handler():
    from mcp_gateway.auth.resource_binding import ResourcePolicy

    return authorize_endpoint(
        _FACADE_ISSUER,
        _CLIENT,
        _REDIRECT,
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
        resource_policy=ResourcePolicy(_GATEWAY_BASE),
        discovery=_StaticDiscovery(),
    )


def _authorize_params(**extra: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "redirect_uri": _REDIRECT,
        "state": "browser-state",
        "code_challenge": _CHALLENGE,
        "code_challenge_method": "S256",
        **extra,
    }


async def test_authorize_accepts_prm_and_agent_resource() -> None:
    handler = _authorize_handler()
    for resource in (f"{_GATEWAY_BASE}/mcp", _AGENT_RESOURCE, _AGENT_RESOURCE + "/"):
        response = await handler(_request(query=_authorize_params(resource=resource)))
        assert response.status_code == 302, resource
        forwarded = parse_qs(urlparse(response.headers["location"]).query)
        assert "resource" not in forwarded


async def test_authorize_rejects_mismatched_resource() -> None:
    handler = _authorize_handler()
    response = await handler(
        _request(query=_authorize_params(resource="https://evil.example.com/mcp"))
    )
    assert response.status_code == 400
    assert json.loads(response.body)["error"] == "invalid_target"


async def test_authorize_absent_resource_is_allowed() -> None:
    response = await _authorize_handler()(_request(query=_authorize_params()))
    assert response.status_code == 302


async def test_authorize_rejects_multiple_distinct_resources() -> None:
    handler = _authorize_handler()
    response = await handler(
        _request(query=_authorize_params(resource=[f"{_GATEWAY_BASE}/mcp", _AGENT_RESOURCE]))
    )
    assert response.status_code == 400
    assert json.loads(response.body)["error"] == "invalid_target"


async def test_authorize_accepts_duplicate_resource_values() -> None:
    handler = _authorize_handler()
    response = await handler(
        _request(query=_authorize_params(resource=[_AGENT_RESOURCE, _AGENT_RESOURCE]))
    )
    assert response.status_code == 302


def _token_handler(*, exchange_token=None):
    from mcp_gateway.auth.resource_binding import ResourcePolicy

    return token_endpoint(
        _FACADE_ISSUER,
        _GATEWAY_BASE,
        client_id=_CLIENT,
        client_secret="secret",
        redirect_uri=_REDIRECT,
        resource_policy=ResourcePolicy(_GATEWAY_BASE),
        exchange_token=exchange_token,
        ssl_verify=False,
        discovery=_StaticDiscovery(),
        upstream_redirect_uri=_UPSTREAM_REDIRECT,
    )


def _token_form(resource: str | list[str] | None = None) -> dict[str, str | list[str]]:
    form: dict[str, str | list[str]] = {
        "grant_type": "authorization_code",
        "code": "code",
        "redirect_uri": _REDIRECT,
        "code_verifier": _VERIFIER,
    }
    if resource is not None:
        form["resource"] = resource
    return form


async def test_token_rejects_mismatched_resource_before_upstream() -> None:
    response = await _token_handler()(
        _request(method="POST", form_body=_token_form("https://evil.example.com/mcp"))
    )
    assert response.status_code == 400
    assert json.loads(response.body)["error"] == "invalid_target"


def _patch_token_client(monkeypatch: pytest.MonkeyPatch, captured: dict) -> None:
    class _Response:
        content = b'{"access_token":"upstream-token","token_type":"Bearer"}'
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
            return _Response()

    monkeypatch.setattr("mcp_gateway.auth.oidc_proxy.httpx.AsyncClient", _Client)


async def test_token_mints_resource_bound_bearer(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}
    _patch_token_client(monkeypatch, captured)
    exchanged: list[tuple[str, str]] = []

    async def exchange(token: str, resource: str) -> str:
        exchanged.append((token, resource))
        return "minted-agent-token"

    response = await _token_handler(exchange_token=exchange)(
        _request(method="POST", form_body=_token_form(_AGENT_RESOURCE))
    )
    assert response.status_code == 200
    assert json.loads(response.body)["access_token"] == "minted-agent-token"
    assert exchanged == [("upstream-token", _AGENT_RESOURCE)]
    # The resource indicator never reaches the provider.
    assert "resource" not in parse_qs(captured["content"].decode())


async def test_token_without_resource_keeps_upstream_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}
    _patch_token_client(monkeypatch, captured)

    async def exchange(token: str, resource: str) -> str:  # pragma: no cover - must not run
        raise AssertionError("exchange must not run without a resource")

    response = await _token_handler(exchange_token=exchange)(
        _request(method="POST", form_body=_token_form())
    )
    assert json.loads(response.body)["access_token"] == "upstream-token"


async def test_token_keeps_upstream_bearer_when_exchange_declines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}
    _patch_token_client(monkeypatch, captured)

    async def exchange(token: str, resource: str) -> None:
        return None

    response = await _token_handler(exchange_token=exchange)(
        _request(method="POST", form_body=_token_form(_AGENT_RESOURCE))
    )
    assert json.loads(response.body)["access_token"] == "upstream-token"
