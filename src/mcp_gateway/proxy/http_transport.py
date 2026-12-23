"""Streamable HTTP transport for the agent-facing /mcp/{agent_guid} endpoint.

Each agent is identified by its GUID in the URL path.  The middleware looks
up the agent by GUID and branches on its ``auth_type``:

- **api_key**: validates ``Authorization: Bearer <api-key>`` against the
  agent's stored hash.

- **oidc**: validates the JWT against the configured authorization server
  and verifies that the JWT's ``preferred_username`` matches the owning
  web UI user's username.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any

from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from mcp_gateway.audit.record import bind_audit_identity
from mcp_gateway.auth.jwt_validator import JWTValidator
from mcp_gateway.auth.resource_binding import AgentTokenIssuer
from mcp_gateway.config import settings
from mcp_gateway.db.models import Agent
from mcp_gateway.metrics import record_agent_auth, record_non_owner_response
from mcp_gateway.proxy.auth_strategies import AuthOutcome, AuthStrategyFactory
from mcp_gateway.proxy.gateway_server import current_principal
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.tool_search import GATEWAY_CALL_TOOL

logger = logging.getLogger(__name__)

_DEBOUNCE_SECONDS = 60

# Well-known path for Protected Resource Metadata (RFC 9728).
_PRM_PATH = "/.well-known/oauth-protected-resource"


async def _json_tool_name(receive: Receive) -> tuple[str | None, Receive]:
    """Buffer a JSON POST body, returning its owner-routing name and a replay.

    The ownership check needs the namespaced tool name for tools/call
    (the namespaced resource URI for resources read/subscribe, T30b, or
    the namespaced prompt name for prompts/get, T31);
    the SDK still needs the body, so it is replayed verbatim to the inner app.
    """
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    body = b"".join(chunks)

    delivered = False

    async def replay() -> MutableMapping[str, Any]:
        nonlocal delivered
        if delivered:
            # Subsequent receive() calls are the SDK watching for a client
            # disconnect. Delegating to the original receive blocks until the
            # real disconnect instead of replaying the body forever (which
            # hangs initialize: more_body stays False and no disconnect arrives).
            return await receive()
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    name: str | None = None
    if body:
        try:
            payload = json.loads(body)
        except UnicodeDecodeError, ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("method") == "tools/call":
            params = payload.get("params")
            if isinstance(params, dict) and isinstance(params.get("name"), str):
                name = params["name"]
                # gateway__call_tool is unnamespaced; the real target is nested
                # in arguments.name. Ownership must be checked against that MCP.
                if name == GATEWAY_CALL_TOOL:
                    arguments = params.get("arguments")
                    if isinstance(arguments, dict) and isinstance(arguments.get("name"), str):
                        name = arguments["name"]
        elif isinstance(payload, dict) and payload.get("method") in {
            "resources/read",
            "resources/subscribe",
            "resources/unsubscribe",
        }:
            # T30b owner routing (G14): the namespaced resource URI carries
            # the owner ({gw}.{ws}.{mcp}+{original}); the owner-hint builder
            # parses either shape. Without this, non-owner replicas would
            # degrade to handle-miss errors instead of the retryable 503.
            params = payload.get("params")
            if isinstance(params, dict) and isinstance(params.get("uri"), str):
                name = params["uri"]
        elif isinstance(payload, dict) and payload.get("method") == "prompts/get":
            # T31 owner routing (G14): the namespaced prompt name carries
            # the owner in the tools scheme ({ws}__{mcp}__{prompt}), which
            # the owner-hint builder parses exactly like a tool name.
            params = payload.get("params")
            if isinstance(params, dict) and isinstance(params.get("name"), str):
                name = params["name"]
    return name, replay


def _bearer_token(scope: Scope) -> str | None:
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
    value = headers.get("authorization", "").strip()
    parts = value.split(maxsplit=1)
    if not parts or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip() if len(parts) > 1 else ""
    return token or None


class AgentAuthMiddleware:
    """Authenticate agents on the MCP transport.

    Extracts ``agent_guid`` from the URL path, looks up the agent, and
    validates credentials using the appropriate auth strategy.
    """

    def __init__(
        self,
        app: Any,
        db_factory: async_sessionmaker[AsyncSession],
        *,
        jwt_validator: JWTValidator | None = None,
        prm_url: str | None = None,
        public_base_url: str | None = None,
        owner_hint: Callable[[int, str | None], Awaitable[str | None]] | None = None,
        agent_token_issuer: AgentTokenIssuer | None = None,
    ) -> None:
        self.app = app
        self.db_factory = db_factory
        self.jwt_validator = jwt_validator
        self.prm_url = prm_url or _PRM_PATH
        self.public_base_url = (public_base_url or "").rstrip("/")
        self.strategy_factory = AuthStrategyFactory(
            jwt_validator,
            db_factory,
            gateway_base_url=self.public_base_url,
            agent_token_issuer=agent_token_issuer,
        )
        self.owner_hint = owner_hint

    # -- Agent lookup ----------------------------------------------------

    async def _lookup_agent_by_guid(self, agent_guid: str) -> Agent | None:
        async with self.db_factory() as db:
            stmt = select(Agent).where(Agent.guid == agent_guid)
            return (await db.execute(stmt)).scalar_one_or_none()

    # -- shared helpers ----------------------------------------------------

    async def _touch_last_seen(self, agent: Agent) -> None:
        now = datetime.now(UTC)
        if agent.last_seen_at is not None:
            if agent.last_seen_at > now - timedelta(seconds=_DEBOUNCE_SECONDS):
                return
        async with self.db_factory() as db:
            await db.execute(update(Agent).where(Agent.id == agent.id).values(last_seen_at=now))
            await db.commit()

    def _not_owner(self, owner: str) -> JSONResponse:
        """Retryable response for requests routed to a non-owning replica."""
        return JSONResponse(
            {
                "error": "mcp_runtime_owner_changed",
                "error_description": (
                    "This MCP's runtime is managed by another gateway replica; retry."
                ),
                "owner": owner,
            },
            status_code=503,
            headers={"Retry-After": "5", "X-Gateway-Owner": owner},
        )

    def _unauthorized(self, detail: str = "Missing bearer token") -> JSONResponse:
        """Build a 401 with the RFC 9728 ``WWW-Authenticate`` challenge."""
        if self.public_base_url:
            full_prm = self.public_base_url + self.prm_url
        else:
            full_prm = self.prm_url
        return JSONResponse(
            {"error": "unauthorized", "error_description": detail},
            status_code=401,
            headers={
                "WWW-Authenticate": (
                    f'Bearer resource_metadata="{full_prm}", scope="openid profile email"'
                ),
            },
        )

    # -- ASGI entry point --------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Extract agent GUID from URL path
        agent_guid = scope.get("path_params", {}).get("agent_guid")
        if not agent_guid:
            # Try to extract from path (for mounted apps)
            path = scope.get("path", "")
            # Path could be /mcp/{guid} or /{guid}
            parts = [p for p in path.split("/") if p]
            if parts and parts[0] == "mcp" and len(parts) >= 2:
                agent_guid = parts[1]
            elif len(parts) >= 1:
                agent_guid = parts[0]
        if not agent_guid:
            logger.warning(f"Missing agent_guid in path: {path}")
            response = self._unauthorized("Missing agent GUID in URL")
            await response(scope, receive, send)
            return

        # Look up agent by GUID
        agent = await self._lookup_agent_by_guid(agent_guid)
        if agent is None or not agent.enabled:
            logger.warning(f"Agent not found or disabled: {agent_guid}")
            record_agent_auth(settings.agent_auth_mode, "unknown_agent")
            response = self._unauthorized("Invalid or disabled agent")
            await response(scope, receive, send)
            return

        # Get bearer token
        token = _bearer_token(scope)
        if not token:
            logger.warning("Missing bearer token")
            record_agent_auth(agent.auth_type, "missing_token")
            response = self._unauthorized("Missing bearer token")
            await response(scope, receive, send)
            return

        # Use strategy pattern for authentication
        strategy = self.strategy_factory.get_strategy(agent.auth_type)
        result = await strategy.authenticate(agent, token)
        # AuthOutcome carries a bounded reason; legacy third-party strategies
        # may still return a plain bool.
        if isinstance(result, AuthOutcome):
            ok, reason = result.ok, result.reason
        else:
            ok, reason = bool(result), "invalid_credentials"
        if not ok:
            logger.warning("Invalid credentials for agent %s (%s)", agent_guid, reason)
            record_agent_auth(agent.auth_type, reason or "invalid_credentials")
            response = self._unauthorized(
                f"Invalid credentials ({reason})" if reason else "Invalid credentials"
            )
            await response(scope, receive, send)
            return

        record_agent_auth(agent.auth_type, "ok")

        if self.owner_hint is not None and agent.workspace_id is not None:
            tool_name: str | None = None
            if scope.get("method") == "POST":
                headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
                if "json" in headers.get("content-type", "").lower():
                    tool_name, receive = await _json_tool_name(receive)
            owner = await self.owner_hint(agent.workspace_id, tool_name)
            if owner is not None:
                record_non_owner_response(str(agent.workspace_id))
                response = self._not_owner(owner)
                await response(scope, receive, send)
                return

        await self._touch_last_seen(agent)

        scope["user"] = AuthenticatedUser(
            AccessToken(
                token=token,
                client_id=f"agent:{agent.id}",
                scopes=["tools"],
                subject=str(agent.id),
            )
        )

        principal_token = current_principal.set(
            AgentPrincipal(
                agent.id,
                agent.name,
                workspace_id=agent.workspace_id,
            )
        )
        # The transport half (IP, UA, trace, MCP session) already came from
        # AuditContextMiddleware; bind the authenticated agent onto that context.
        bind_audit_identity(actor_type="agent", actor_id=str(agent.id), actor_name=agent.name)
        try:
            await self.app(scope, receive, send)
        finally:
            current_principal.reset(principal_token)
