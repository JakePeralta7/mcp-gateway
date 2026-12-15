"""OIDC login flow for web UI users.

Handles the authorization code flow: redirect to the provider, callback,
token exchange, and session creation.  Uses the same OIDC client as MCP
agent auth (single pre-registered provider client).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from base64 import urlsafe_b64encode
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.csrf import set_csrf_cookie
from mcp_gateway.auth.jwt_validator import InvalidTokenError, JWTValidator
from mcp_gateway.auth.oidc_discovery import DiscoveryError, OidcDiscovery
from mcp_gateway.config import settings
from mcp_gateway.db.models import User
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.ca_bundle import oidc_ssl_verify
from mcp_gateway.proxy.audit import details, record_audit
from mcp_gateway.security.client_ip import client_ip_from_request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/oidc", tags=["oidc-auth"])

# Generic failure detail for every human-login gate rejection: one shape
# for unknown user, wrong group, missing/malformed claim and unconfigured
# gate, so the response never oracles which check failed.
_OIDC_LOGIN_FAILED_DETAIL = "OIDC login failed"
_OIDC_BASE_SCOPES = ("openid", "profile", "email")
# Requested on the authorize leg whenever the gate is configured (the
# authorize leg refuses to start at all while it is not). Issuers emit the
# membership claim under this scope; its claim name is oidc_role_claim.
_OIDC_GATE_SCOPE = "groups"


class OIDCConfigOut(BaseModel):
    enabled: bool


@router.get("/config", response_model=OIDCConfigOut)
async def oidc_config() -> OIDCConfigOut:
    """Return whether OIDC is configured (no auth required)."""
    return OIDCConfigOut(enabled=_issuer_enabled())


def _b64url(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode()


def _pkce_pair() -> tuple[str, str]:
    """Generate a PKCE code_verifier and code_challenge."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _verify(ssl_verify: bool | str | None) -> bool | str:
    """Resolve deferred TLS verification (None -> trusted-CA bundle/settings)."""
    return oidc_ssl_verify() if ssl_verify is None else ssl_verify


async def _fetch_discovery(issuer: str, ssl_verify: bool | str | None = None) -> dict:
    """Load discovery through the shared, issuer-validated helper.

    ``OidcDiscovery.get()`` checks that the document's ``issuer`` matches the
    configured issuer before any endpoint from the document is used.  Returning
    the validated metadata keeps the existing dict-based call sites unchanged.
    """
    loader = OidcDiscovery(issuer, ssl_verify=ssl_verify)
    try:
        doc = await loader.get()
    finally:
        await loader.close()
    return doc.metadata


async def _exchange_code(
    code: str,
    verifier: str,
    discovery: dict,
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    ssl_verify: bool | str | None = None,
) -> dict:
    token_url = discovery["token_endpoint"]
    async with httpx.AsyncClient(timeout=10.0, verify=_verify(ssl_verify)) as client:
        resp = await client.post(
            token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
        )
        resp.raise_for_status()
        return resp.json()


async def _fetch_userinfo(
    userinfo_endpoint: str,
    access_token: str,
    *,
    ssl_verify: bool | str | None = None,
) -> dict:
    async with httpx.AsyncClient(timeout=10.0, verify=_verify(ssl_verify)) as client:
        resp = await client.get(
            userinfo_endpoint,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        resp.raise_for_status()
        return resp.json()


def _issuer_enabled() -> bool:
    return bool(settings.oidc_issuer_url and settings.oidc_client_id)


def _configured_allowed_groups() -> frozenset[str]:
    """Operator-configured OIDC login gate groups (empty = fail closed)."""
    raw: object = settings.oidc_allowed_groups
    values: set[str] = set()
    if isinstance(raw, str):
        values.update(part.strip() for part in raw.split(","))
    elif isinstance(raw, (list, tuple, set, frozenset)):
        for item in raw:
            if isinstance(item, str):
                values.add(item.strip())
    values.discard("")
    return frozenset(values)


def _claim_group_values(value: object) -> frozenset[str] | None:
    """Normalize a membership claim value, or None when malformed.

    Accepted shapes: a list of strings (what Pocket ID emits) and a
    space-delimited string. Anything else — including a list holding a
    non-string — is malformed and rejects.
    """
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, (list, tuple)):
        if not all(isinstance(item, str) for item in value):
            return None
        return frozenset(item.strip() for item in value if item.strip())
    return None


def _oidc_groups_gate_reject_reason(claims: Mapping[str, Any]) -> str | None:
    """Log-only gate outcome: None when the gate passes, else a reason token.

    Only the claim named by ``oidc_role_claim`` counts — no other claim
    (email, name, role-like fields) can substitute for membership. Values
    match exactly (case-sensitive).
    """
    raw_claim_name: object = settings.oidc_role_claim
    claim_name = raw_claim_name.strip() if isinstance(raw_claim_name, str) else ""
    if not claim_name:
        return "claim_name_unconfigured"
    if not _configured_allowed_groups():
        return "allowed_groups_unconfigured"
    if claim_name not in claims:
        return "claim_missing"
    values = _claim_group_values(claims[claim_name])
    if values is None:
        return "claim_malformed"
    if not values & _configured_allowed_groups():
        return "not_a_member"
    return None


@router.get("/authorize")
async def oidc_authorize() -> Response:
    """Redirect the browser to the OIDC provider's authorization endpoint."""
    if not _issuer_enabled():
        raise HTTPException(status_code=404, detail="OIDC not configured")
    if not _configured_allowed_groups():
        # Fail closed before any issuer round-trip: an enabled issuer with
        # no gate configured would provision any authenticated user.
        logger.warning("OIDC authorize rejected: allowed groups not configured")
        raise HTTPException(status_code=403, detail=_OIDC_LOGIN_FAILED_DETAIL)

    try:
        discovery = await _fetch_discovery(settings.oidc_issuer_url, ssl_verify=None)
    except DiscoveryError as exc:
        logger.error("OIDC discovery failed: %s", exc)
        raise HTTPException(status_code=502, detail="OIDC discovery failed") from exc
    verifier, challenge = _pkce_pair()
    nonce = secrets.token_urlsafe(16)

    params = {
        "client_id": settings.oidc_client_id,
        "response_type": "code",
        "redirect_uri": settings.oidc_redirect_uri,
        "scope": " ".join([*_OIDC_BASE_SCOPES, _OIDC_GATE_SCOPE]),
        "state": secrets.token_urlsafe(16),
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{discovery['authorization_endpoint']}?{urlencode(params)}"

    response = Response(status_code=302)
    response.headers["Location"] = auth_url

    # Store PKCE verifier, state and nonce in a short-lived cookie so the
    # callback can retrieve and verify them.  The cookie is httpOnly +
    # same-site + short-lived; the values themselves are random and secret.
    import json as _json

    state_data = _json.dumps({"verifier": verifier, "state": params["state"], "nonce": nonce})
    response.set_cookie(
        "oidc_state",
        state_data,
        max_age=300,  # 5 minutes
        httponly=True,
        secure=settings.session_cookie_secure_effective,
        samesite="lax",
        path="/",
    )

    return response


@router.get("/callback")
async def oidc_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Handle the OIDC callback: validate code, find-or-create user, set session."""
    from mcp_gateway.auth.sessions import create_user_session

    if error:
        raise HTTPException(status_code=400, detail=f"OIDC error: {error}")
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    # Retrieve PKCE verifier + expected state/nonce from cookie
    state_cookie = request.cookies.get("oidc_state")
    if not state_cookie:
        raise HTTPException(status_code=400, detail="Missing OIDC state cookie")

    import json as _json

    try:
        state_data = _json.loads(state_cookie)
    except _json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid OIDC state cookie") from None

    verifier = state_data.get("verifier", "")
    stored_state = state_data.get("state", "")
    stored_nonce = state_data.get("nonce", "")

    # Bind this callback to the browser that started the flow: a fresh random
    # ``state`` compared in constant time (OIDC/OWASP CSRF control).  A replayed
    # or attacker-forged callback fails here, before any code exchange.
    if not state or not stored_state or not hmac.compare_digest(state, stored_state):
        raise HTTPException(status_code=400, detail="Invalid OIDC state parameter")

    # Fail closed when the gate is unconfigured. Only when OIDC is enabled:
    # with no issuer/client configured the disabled posture above/below is
    # unchanged (the discovery fetch fails as it did before).
    if _issuer_enabled() and not _configured_allowed_groups():
        logger.warning("OIDC callback rejected: allowed groups not configured")
        raise HTTPException(status_code=403, detail=_OIDC_LOGIN_FAILED_DETAIL)

    # Load provider endpoints (issuer-validated) before exchanging the code.
    try:
        discovery = await _fetch_discovery(settings.oidc_issuer_url, ssl_verify=None)
    except DiscoveryError as exc:
        logger.error("OIDC discovery failed: %s", exc)
        raise HTTPException(status_code=502, detail="OIDC discovery failed") from exc

    # Exchange code for tokens
    try:
        token_data = await _exchange_code(
            code,
            verifier,
            discovery,
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret,
            redirect_uri=settings.oidc_redirect_uri,
            ssl_verify=None,
        )
    except Exception as exc:
        logger.error("OIDC token exchange failed: %s", exc)
        raise HTTPException(status_code=502, detail="OIDC token exchange failed") from exc

    access_token = token_data.get("access_token", "")
    if not access_token:
        raise HTTPException(status_code=502, detail="No access token in OIDC response")

    # Validate the id_token returned by the token endpoint: signature against
    # the issuer JWKS, iss, aud (this client), exp/nbf/iat, sub — and finally
    # the nonce we sent, which ties the assertion to this auth request.
    id_token = token_data.get("id_token", "")
    if not id_token:
        raise HTTPException(status_code=502, detail="No id_token in OIDC response")

    validator = JWTValidator(
        issuer_url=settings.oidc_issuer_url,
        audience=settings.oidc_client_id,
        jwks_cache_ttl=settings.oidc_jwks_cache_ttl,
        ssl_verify=oidc_ssl_verify(),
        jwks_uri=discovery.get("jwks_uri"),
    )
    try:
        id_token_claims = await validator.validate(id_token)
    except InvalidTokenError as exc:
        logger.error("OIDC id_token validation failed: %s", exc)
        raise HTTPException(status_code=502, detail="OIDC id_token validation failed") from exc
    finally:
        await validator.close()

    nonce_claim = id_token_claims.get("nonce")
    if (
        not stored_nonce
        or not isinstance(nonce_claim, str)
        or not hmac.compare_digest(nonce_claim, stored_nonce)
    ):
        raise HTTPException(status_code=400, detail="OIDC nonce mismatch")

    # Fetch user info (profile claims not carried in the id_token)
    userinfo_endpoint = discovery.get("userinfo_endpoint", "")
    if not userinfo_endpoint:
        raise HTTPException(status_code=502, detail="OIDC provider has no userinfo endpoint")

    try:
        userinfo = await _fetch_userinfo(userinfo_endpoint, access_token, ssl_verify=None)
    except Exception as exc:
        logger.error("OIDC userinfo fetch failed: %s", exc)
        raise HTTPException(status_code=502, detail="OIDC userinfo fetch failed") from exc

    # Identity: prefer the validated (signed) id_token claims, fall back to
    # userinfo for anything the token did not carry.
    oidc_subject = id_token_claims.get("sub") or userinfo.get("sub", "")
    preferred_username = (
        id_token_claims.get("preferred_username")
        or userinfo.get("preferred_username")
        or oidc_subject
    )
    display_name = id_token_claims.get("name") or userinfo.get("name") or preferred_username
    email = id_token_claims.get("email") or userinfo.get("email")

    if not preferred_username or not oidc_subject:
        raise HTTPException(
            status_code=502, detail="OIDC response missing preferred_username or sub"
        )

    # Groups gate, before find-or-create and before any session exists: a
    # rejection creates no account and logs nobody in, for existing and new
    # subjects alike. Membership is read ONLY from the validated (signed)
    # id_token claims. Userinfo is unsigned in this flow and its subject is
    # not bound to the token subject, so a userinfo groups value must never
    # satisfy the gate — not even when the token omits the claim. (The
    # identity fields above keep their pre-existing userinfo fallback; the
    # gate deliberately does not.)
    reject_reason = _oidc_groups_gate_reject_reason(id_token_claims)
    if reject_reason is not None:
        logger.warning("OIDC login rejected by groups gate (%s)", reject_reason)
        await record_audit(
            actor_type="user",
            actor_id=None,
            operation="user_login_failed",
            status="error",
            reason="oidc_groups_not_permitted",
            details=details(username=preferred_username),
        )
        raise HTTPException(status_code=403, detail=_OIDC_LOGIN_FAILED_DETAIL)

    # Find or create user
    user = (
        await db.execute(select(User).where(User.oidc_subject == oidc_subject))
    ).scalar_one_or_none()

    if user is None:
        # Check username uniqueness
        existing_name = (
            await db.execute(select(User).where(User.username == preferred_username))
        ).scalar_one_or_none()
        if existing_name is not None:
            # Append a suffix to avoid collision
            preferred_username = f"{preferred_username}-{oidc_subject[:8]}"

        user = User(
            username=preferred_username,
            oidc_subject=oidc_subject,
            display_name=display_name,
            email=email,
            enabled=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        logger.info("Auto-provisioned OIDC user %r (sub=%s)", preferred_username, oidc_subject)

    if not user.enabled:
        await record_audit(
            actor_type="user",
            actor_id=str(user.id),
            actor_name=user.username,
            operation="user_login_failed",
            status="error",
            reason="user_disabled",
            details=details(username=user.username),
        )
        raise HTTPException(status_code=403, detail="User account is disabled")

    # Create session
    raw_token = await create_user_session(
        db,
        user,
        ip=client_ip_from_request(request),
        user_agent=request.headers.get("user-agent"),
    )

    await record_audit(
        actor_type="user",
        actor_id=str(user.id),
        actor_name=user.username,
        operation="user_login",
        details=details(username=user.username),
    )

    # Set session cookie and redirect to the app
    response = Response(status_code=302)
    response.headers["Location"] = "/"
    response.set_cookie(
        settings.session_cookie_name,
        raw_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure_effective,
        samesite="strict",
        path="/",
    )
    # The SPA-readable half of the double-submit pair, bound to this session.
    set_csrf_cookie(response, raw_token)
    # Consume the one-shot state cookie (previously dropped with the old
    # injected Response, so the values lingered until max_age).
    response.delete_cookie("oidc_state", path="/")
    return response
