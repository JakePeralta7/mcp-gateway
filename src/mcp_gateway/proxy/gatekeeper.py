"""Execution gatekeeper for the MCP tool-call path.

Every ``tools/call`` from an agent passes through the gatekeeper, which enforces
the tool-existence and RBAC gate, checks the response cache, and invokes the
downstream MCP. Caching only applies to tools annotated ``readOnlyHint``
(``idempotentHint`` alone never enables caching: idempotent does not imply
read-only), so stateful tools are never cached.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import mcp.types as types
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.approvals import expire_pending_approval
from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import ToolApproval
from mcp_gateway.db.retry import run_with_fresh_session
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.primitives import (
    REASON_MALFORMED,
    REASON_UNKNOWN_HANDLE,
    REASON_WORKSPACE_MISMATCH,
    InvalidPromptNameError,
    InvalidResourceUriError,
    is_namespaceable_uri,
    namespace_prompt_name,
    namespace_resource_uri,
    parse_namespaced_prompt_name,
    parse_namespaced_uri,
)
from mcp_gateway.mcps.tool_annotations import annotation_value, classify_tool_class
from mcp_gateway.metrics import record_cache_hit, record_cache_miss, record_hitl_approval
from mcp_gateway.proxy.approval_notifier import notifier
from mcp_gateway.proxy.audit import current_audit_context, details, hash_args, record_audit
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.rbac import (
    AgentPrincipal,
    get_agent_with_grants,
    permission_matches,
    resolve_grant,
)
from mcp_gateway.proxy.settings import ProxySettings, resolve_proxy_settings
from mcp_gateway.proxy.tool_search import (
    GATEWAY_CALL_TOOL,
    GATEWAY_SEARCH_TOOL,
    GATEWAY_TOOL_NAMES,
    ToolSearcher,
    synthetic_tools,
)
from mcp_gateway.proxy.tools_list import (
    CacheScope,
    aggregate_cache_hints,
    sort_tools,
    with_cache_hints,
)
from mcp_gateway.proxy.webhook import send_approval_request
from mcp_gateway.security.approval_tokens import sign_approval_token
from mcp_gateway.security.rate_limit import (
    AGENT_TOOL_CALLS_SCOPE,
    AGENT_TOOL_CALLS_WINDOW_SECONDS,
    RateLimitDecision,
    increment_fixed_window,
)

logger = logging.getLogger(__name__)

HITL_TIMEOUT_SECONDS = 300.0  # 5 minutes default
HITL_POLL_INTERVAL = 1.0  # 1 second

# Slug pattern: lowercase alphanumeric and hyphens only
SLUG_PATTERN = re.compile(r"^[a-z0-9-]+$")


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


@dataclass
class ToolCallOutcome:
    """Structured result of a gatekeeper check so callers can audit it."""

    result: CallToolResult
    status: str  # ok | denied | error | unavailable
    mcp_id: int | None
    tool: str | None
    cached: bool = False
    args_hash: str | None = None
    reason: str | None = None
    policy_version: str | None = None
    tool_class: str | None = None
    hitl_confirm_fallback: bool = False


@dataclass(frozen=True)
class ToolCallContext:
    """Outcome fields shared by every branch of a single gatekeeper call.

    Factories keep the audit fields identical across the deny/error/unavailable
    paths while removing the repeated eight-line ``ToolCallOutcome(...)`` blocks.
    """

    mcp_id: int | None
    tool: str | None
    args_hash: str | None = None
    policy_version: str | None = None
    tool_class: str | None = None
    hitl_confirm_fallback: bool = False

    def outcome(
        self,
        result: CallToolResult,
        status: str,
        *,
        reason: str | None = None,
        cached: bool = False,
        hitl_confirm_fallback: bool | None = None,
    ) -> ToolCallOutcome:
        return ToolCallOutcome(
            result,
            status,
            self.mcp_id,
            self.tool,
            cached=cached,
            args_hash=self.args_hash,
            reason=reason,
            policy_version=self.policy_version,
            tool_class=self.tool_class,
            hitl_confirm_fallback=(
                self.hitl_confirm_fallback
                if hitl_confirm_fallback is None
                else hitl_confirm_fallback
            ),
        )

    def denied(
        self, message: str, *, reason: str | None = None, hitl_confirm_fallback: bool | None = None
    ) -> ToolCallOutcome:
        return self.outcome(
            _error_result(message),
            "denied",
            reason=reason,
            hitl_confirm_fallback=hitl_confirm_fallback,
        )

    def error(
        self, message: str, *, reason: str | None = None, hitl_confirm_fallback: bool | None = None
    ) -> ToolCallOutcome:
        return self.outcome(
            _error_result(message),
            "error",
            reason=reason,
            hitl_confirm_fallback=hitl_confirm_fallback,
        )

    def unavailable(self, message: str) -> ToolCallOutcome:
        return self.outcome(_error_result(message), "unavailable", reason="mcp_unavailable")

    def ok(self, result: CallToolResult, *, cached: bool = False) -> ToolCallOutcome:
        return self.outcome(result, "ok", cached=cached)


def _gateway_tool_name(ws_slug: str, mcp_slug: str, tool_name: str) -> str:
    return f"{ws_slug}__{mcp_slug}__{tool_name}"


def _parse_tool_name(name: str) -> tuple[str, str, str] | None:
    # Workspace and MCP slugs are always [a-z0-9-] (no "__"), so the FIRST two
    # separators bound them and the tool name is allowed to contain "__"
    # itself (M2: rsplit would misparse "ws__mcp__a__b").
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    ws_slug, mcp_slug, tool_name = parts
    if not SLUG_PATTERN.match(ws_slug) or not SLUG_PATTERN.match(mcp_slug):
        return None
    return ws_slug, mcp_slug, tool_name


class Gatekeeper:
    def __init__(
        self,
        manager: McpManager,
        db_factory: async_sessionmaker[AsyncSession],
        cache: TTLCache | None = None,
        *,
        settings: ProxySettings | None = None,
        **legacy: Any,  # old keyword arguments stay supported
    ) -> None:
        cfg = resolve_proxy_settings(settings, **legacy)
        self.manager = manager
        self.db_factory = db_factory
        self.cache = cache if cache is not None else TTLCache()
        self.cache_ttl_seconds = max(0.0, cfg.cache_ttl_seconds)
        self.hitl_timeout_seconds = max(1.0, cfg.hitl_timeout_seconds)
        self.public_base_url = cfg.public_base_url.rstrip("/")
        self.default_exposure_mode = (
            cfg.tool_exposure_mode if cfg.tool_exposure_mode in {"full", "search"} else "full"
        )
        self.tool_search_min_tools = max(0, cfg.tool_search_min_tools)
        self.agent_tool_calls_per_minute = max(0, cfg.agent_tool_calls_per_minute)
        self.tool_search_pinned = {
            name.strip() for name in cfg.tool_search_always_visible.split(",") if name.strip()
        }
        for name in sorted(self.tool_search_pinned):
            if _parse_tool_name(name) is None:
                logger.warning(
                    "tool_search_always_visible_invalid",
                    extra={"name": name},
                )
        self.searcher = ToolSearcher(
            strategy=cfg.tool_search_strategy,
            max_results=cfg.tool_search_max_results,
            result_format=cfg.tool_search_result_format,
        )

    # -- tools/list --------------------------------------------------------

    async def _visible_tools(
        self, principal: AgentPrincipal
    ) -> tuple[Any | None, list[types.Tool], list[int | None]]:
        """The agent's RBAC-filtered, namespaced catalog (and its agent row).

        Tools come back sorted by namespaced name (deterministic wire
        order regardless of handle iteration). The third element carries
        one downstream list-result TTL per handle that contributed at
        least one visible tool, for cache-hint aggregation.
        """
        async with self.db_factory() as db:
            agent = await get_agent_with_grants(db, principal.agent_id)
            if agent is None:
                return None, [], []
            grant = await resolve_grant(db, agent)
        tools: list[types.Tool] = []
        ttl_candidates: list[int | None] = []
        for handle in self.manager.connected_handles():
            if handle.mcp.workspace_id != principal.workspace_id:
                continue
            handle_ttl_ms = getattr(handle, "list_ttl_ms", None)
            handle_scope = getattr(handle, "list_cache_scope", None)
            contributed = False
            for tool in handle.tools:
                if grant.allows(handle.mcp.id, tool.name, classify_tool_class(tool)):
                    tools.append(
                        self._namespaced_tool(
                            handle.ws_slug,
                            handle.slug,
                            tool,
                            cache_ttl_ms=handle_ttl_ms,
                            cache_scope=handle_scope,
                        )
                    )
                    contributed = True
            if contributed:
                ttl_candidates.append(handle_ttl_ms)
        return agent, sort_tools(tools), ttl_candidates

    @staticmethod
    def _namespaced_tool(
        ws_slug: str,
        slug: str,
        tool: types.Tool,
        *,
        cache_ttl_ms: int | None = None,
        cache_scope: str | None = None,
    ) -> types.Tool:
        """Copy ``tool`` under its namespaced name, preserving every other field.

        ``model_copy`` keeps title/icons/execution/meta/annotations exactly as
        the downstream MCP declared them; reconstructing a ``types.Tool``
        field-by-field silently dropped everything not listed. When the
        source handle declared modern list-result cache hints, they are
        stamped into ``_meta`` (per-tool carriage; see proxy/tools_list);
        a handle that declared none leaves the tool exactly as downstream
        sent it -- no fabricated defaults.
        """
        namespaced = tool.model_copy(update={"name": _gateway_tool_name(ws_slug, slug, tool.name)})
        if cache_ttl_ms is None:
            return namespaced
        return with_cache_hints(
            namespaced, ttl_ms=cache_ttl_ms, cache_scope=cache_scope or "private"
        )

    def _agent_tool_calls_per_minute(self) -> int:
        """Effective per-agent quota, preferring the hot-reloaded DB value.

        The key is ``restart_required=False``: when the config store is loaded
        its value wins, so a Settings change applies without a restart.
        Otherwise (direct construction in tests, store not configured yet)
        fall back to the ProxySettings snapshot.
        """
        try:
            from mcp_gateway.config_store import ConfigStore

            store = ConfigStore.instance()
        except RuntimeError:
            return self.agent_tool_calls_per_minute
        if not store.loaded:
            return self.agent_tool_calls_per_minute
        value = store.get_effective("agent_tool_calls_per_minute", self.agent_tool_calls_per_minute)
        try:
            return max(0, int(value))
        except TypeError, ValueError:
            return self.agent_tool_calls_per_minute

    async def _check_agent_quota(self, agent_id: int) -> RateLimitDecision | None:
        """Record one tool call against the agent's shared quota window.

        Returns ``None`` when the quota is disabled (0 = unlimited) or when
        the counter store is unavailable (fail-open: the call path already
        required Postgres to load the agent, so a counter failure here is a
        transient blip rather than a dead database).
        """
        limit = self._agent_tool_calls_per_minute()
        if limit <= 0:
            return None
        try:
            return await increment_fixed_window(
                self.db_factory,
                scope=AGENT_TOOL_CALLS_SCOPE,
                key=str(agent_id),
                limit=limit,
                window_seconds=AGENT_TOOL_CALLS_WINDOW_SECONDS,
            )
        except Exception:  # noqa: BLE001 - fail open, see docstring
            logger.warning(
                "agent quota counter unavailable; allowing tool call",
                extra={"agent_id": agent_id, "quota_limit_per_minute": limit},
                exc_info=True,
            )
            return None

    def _effective_exposure_mode(self, agent: Any) -> str:
        mode = getattr(agent, "tool_exposure_mode", None) or self.default_exposure_mode
        return mode if mode in {"full", "search"} else "full"

    def _search_active(self, agent: Any, tools: list[types.Tool]) -> bool:
        if self._effective_exposure_mode(agent) != "search":
            return False
        return len(tools) >= self.tool_search_min_tools

    async def list_catalog(
        self, principal: AgentPrincipal | None
    ) -> tuple[list[types.Tool], int, CacheScope]:
        """Full (unpaginated) agent-facing catalog plus aggregated cache hints.

        The list is sorted by tool name in both exposure modes. ``ttlMs``
        is the minimum downstream list-result TTL over contributing
        handles (0 = immediately stale when none declared one); the scope
        is always ``"private"`` because the catalog is filtered per agent
        (see proxy/tools_list.aggregate_cache_hints). Pagination and
        version gating happen in the gateway server on top of this.
        """
        if principal is None:
            return [], 0, "private"
        agent, tools, ttl_candidates = await self._visible_tools(principal)
        if agent is None:
            return [], 0, "private"
        ttl_ms, cache_scope = aggregate_cache_hints(ttl_candidates)
        if self._search_active(agent, tools):
            pinned = [t for t in tools if t.name in self.tool_search_pinned]
            return sort_tools([*pinned, *synthetic_tools()]), ttl_ms, cache_scope
        return tools, ttl_ms, cache_scope

    async def list_tools(self, principal: AgentPrincipal | None) -> list[types.Tool]:
        tools, _ttl_ms, _cache_scope = await self.list_catalog(principal)
        return tools

    # -- resources/prompts substrate (T30a; serving rides it in T30b/T31) --

    async def _visible_primitives(
        self, principal: AgentPrincipal
    ) -> tuple[
        Any | None,
        list[types.Resource],
        list[types.ResourceTemplate],
        list[types.Prompt],
    ]:
        (
            agent,
            resources,
            templates,
            prompts,
            _r_ttl,
            _t_ttl,
        ) = await self._visible_primitives_with_hints(principal)
        return agent, resources, templates, prompts

    async def _visible_primitives_with_hints(
        self, principal: AgentPrincipal
    ) -> tuple[
        Any | None,
        list[types.Resource],
        list[types.ResourceTemplate],
        list[types.Prompt],
        list[int | None],
        list[int | None],
    ]:
        """The agent's visible primitives inventories (and its agent row).

        Phase-1 rule (T29 section 4.1), intersection of:

        * workspace match (``handle.mcp.workspace_id`` is the principal's),
        * lease-owned connected handle (``manager.connected_handles()``),
        * downstream-advertised capability (the handle's captured
          ``server_capabilities`` has ``resources`` / ``prompts`` present;
          unknown capabilities are treated as not advertised), and
        * whole-MCP wildcard grant only -- ``(mcp_id, "*")`` in the
          agent's grant. Exact-tool grants and class grants expose NO
          resources/prompts in phase 1: fail-safe for exactly the
          sensitive high-privilege MCPs, which can only be granted
          per-tool. Primitive-scoped grants are a separable follow-up.

        Returned definitions are namespaced copies (gateway-visible
        URIs/names), sorted by namespaced URI/name; stored handle
        inventory is never mutated. Callers apply the search-mode gate
        (see the public wrappers).
        """
        async with self.db_factory() as db:
            agent = await get_agent_with_grants(db, principal.agent_id)
            if agent is None:
                return None, [], [], [], [], []
            grant = await resolve_grant(db, agent)
        resources: list[types.Resource] = []
        templates: list[types.ResourceTemplate] = []
        prompts: list[types.Prompt] = []
        resources_ttl_candidates: list[int | None] = []
        templates_ttl_candidates: list[int | None] = []
        for handle in self.manager.connected_handles():
            if handle.mcp.workspace_id != principal.workspace_id:
                continue
            if (handle.mcp.id, "*") not in grant.allowed:
                continue
            caps = getattr(handle, "server_capabilities", None)
            if caps is None:
                continue
            if getattr(caps, "resources", None) is not None:
                contributed_r = False
                contributed_t = False
                for resource in getattr(handle, "resources", None) or []:
                    if not is_namespaceable_uri(resource.uri):
                        continue
                    contributed_r = True
                    resources.append(
                        resource.model_copy(
                            update={
                                "uri": namespace_resource_uri(
                                    handle.ws_slug, handle.slug, resource.uri
                                )
                            }
                        )
                    )
                for template in getattr(handle, "resource_templates", None) or []:
                    if not is_namespaceable_uri(template.uri_template):
                        continue
                    contributed_t = True
                    templates.append(
                        template.model_copy(
                            update={
                                "uri_template": namespace_resource_uri(
                                    handle.ws_slug, handle.slug, template.uri_template
                                )
                            }
                        )
                    )
                if contributed_r:
                    resources_ttl_candidates.append(getattr(handle, "resources_list_ttl_ms", None))
                if contributed_t:
                    templates_ttl_candidates.append(
                        getattr(handle, "resource_templates_list_ttl_ms", None)
                    )
            if getattr(caps, "prompts", None) is not None:
                for prompt in getattr(handle, "prompts", None) or []:
                    if not prompt.name:
                        continue
                    prompts.append(
                        prompt.model_copy(
                            update={
                                "name": namespace_prompt_name(
                                    handle.ws_slug, handle.slug, prompt.name
                                )
                            }
                        )
                    )
        resources.sort(key=lambda resource: resource.uri)
        templates.sort(key=lambda template: template.uri_template)
        prompts.sort(key=lambda prompt: prompt.name)
        return (
            agent,
            resources,
            templates,
            prompts,
            resources_ttl_candidates,
            templates_ttl_candidates,
        )

    async def list_visible_resources(
        self, principal: AgentPrincipal | None
    ) -> tuple[list[types.Resource], list[types.ResourceTemplate]]:
        """Visible (resources, templates) for one agent; serving seam (T30b).

        Empty when the principal/agent is unknown, and in search
        exposure mode: search mode zeroes primitives outright (the
        fail-safe reading of T29 section 2.5 -- the tools search
        threshold logic is tools-specific and must not let primitives
        leak through a below-threshold catalog). Sorted by namespaced
        URI / URI template.
        """
        if principal is None:
            return [], []
        agent, resources, templates, _prompts = await self._visible_primitives(principal)
        if agent is None or self._effective_exposure_mode(agent) == "search":
            return [], []
        return resources, templates

    async def list_resources_with_hints(
        self, principal: AgentPrincipal | None
    ) -> tuple[
        list[types.Resource], list[types.ResourceTemplate], int, CacheScope, int, CacheScope
    ]:
        """Visible resources/templates plus aggregated result cache hints.

        Same visibility/zeroing rule as list_visible_resources. TTLs follow
        the T27a aggregate (minimum over contributing handles, a handle
        with no captured hint counting as 0; scope always private because
        the lists are RBAC-filtered per agent). Resources and templates
        aggregate over their own contributing handles. Search mode and
        unknown principals return empty lists with 0/private hints.
        """
        if principal is None:
            return [], [], 0, "private", 0, "private"
        (
            agent,
            resources,
            templates,
            _prompts,
            r_candidates,
            t_candidates,
        ) = await self._visible_primitives_with_hints(principal)
        if agent is None or self._effective_exposure_mode(agent) == "search":
            return [], [], 0, "private", 0, "private"
        r_ttl, r_scope = aggregate_cache_hints(r_candidates)
        t_ttl, t_scope = aggregate_cache_hints(t_candidates)
        return resources, templates, r_ttl, r_scope, t_ttl, t_scope

    async def list_visible_prompts(self, principal: AgentPrincipal | None) -> list[types.Prompt]:
        """Visible prompts for one agent; serving seam (T31).

        Same phase-1 rule and search-mode zeroing as
        ``list_visible_resources``. Sorted by namespaced prompt name.
        """
        if principal is None:
            return []
        agent, _resources, _templates, prompts = await self._visible_primitives(principal)
        if agent is None or self._effective_exposure_mode(agent) == "search":
            return []
        return prompts

    def resolve_resource_owner(self, principal: AgentPrincipal, uri: str) -> tuple[McpHandle, str]:
        """Resolve a namespaced resource URI to (owner handle, original URI).

        Structural parse (``gw.{ws}.{mcp}+{original}``, slug-validated),
        handle existence, and workspace match -- fail-closed with a
        coded ``InvalidResourceUriError`` (``reason``: malformed /
        unknown_handle / workspace_mismatch). The T30b serving layer
        maps that error to ``MCPError(code=INVALID_PARAMS (-32602),
        message="invalid resource uri")``, mirroring the gateway
        server's invalid-cursor shape. Grant/capability/connected
        checks are layered by the serving caller on top of this
        identity resolution.
        """
        parsed = parse_namespaced_uri(uri)
        if parsed is None:
            raise InvalidResourceUriError(
                f"malformed namespaced resource URI: {uri!r}", reason=REASON_MALFORMED
            )
        handle = self.manager.handle_by_namespace(parsed.ws_slug, parsed.mcp_slug)
        if handle is None:
            raise InvalidResourceUriError(
                f"no MCP handle for namespaced resource URI: {uri!r}",
                reason=REASON_UNKNOWN_HANDLE,
            )
        if handle.mcp.workspace_id != principal.workspace_id:
            raise InvalidResourceUriError(
                f"resource URI belongs to another workspace: {uri!r}",
                reason=REASON_WORKSPACE_MISMATCH,
            )
        return handle, parsed.original_uri

    def resolve_prompt_owner(self, principal: AgentPrincipal, name: str) -> tuple[McpHandle, str]:
        """Resolve a namespaced prompt name to (owner handle, native name).

        Prompt analog of ``resolve_resource_owner`` (tools-scheme
        ``{ws}__{mcp}__{prompt}`` parse, handle existence, workspace
        match), raising the coded ``InvalidPromptNameError`` family for
        T31 to map to -32602 at the edge.
        """
        parsed = parse_namespaced_prompt_name(name)
        if parsed is None:
            raise InvalidPromptNameError(
                f"malformed namespaced prompt name: {name!r}", reason=REASON_MALFORMED
            )
        handle = self.manager.handle_by_namespace(parsed.ws_slug, parsed.mcp_slug)
        if handle is None:
            raise InvalidPromptNameError(
                f"no MCP handle for namespaced prompt name: {name!r}",
                reason=REASON_UNKNOWN_HANDLE,
            )
        if handle.mcp.workspace_id != principal.workspace_id:
            raise InvalidPromptNameError(
                f"prompt name belongs to another workspace: {name!r}",
                reason=REASON_WORKSPACE_MISMATCH,
            )
        return handle, parsed.original_name

    async def _handle_search(
        self,
        principal: AgentPrincipal,
        arguments: dict[str, Any],
        *,
        protocol_version: str | None = None,
    ) -> ToolCallOutcome:
        ctx = ToolCallContext(None, GATEWAY_SEARCH_TOOL, hash_args(arguments))
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return ctx.denied("query is required", reason="bad_request")
        _, tools, _candidates = await self._visible_tools(principal)
        matched = await self.searcher.search(tools, query)
        text = self.searcher.render(matched, protocol_version=protocol_version)
        return ctx.ok(CallToolResult(content=[TextContent(type="text", text=text)]))

    async def _handle_call_proxy(
        self,
        principal: AgentPrincipal,
        arguments: dict[str, Any],
        name: str,
        *,
        protocol_version: str | None = None,
    ) -> ToolCallOutcome:
        ctx = ToolCallContext(None, name, hash_args(arguments))
        inner_name = arguments.get("name")
        if not isinstance(inner_name, str) or inner_name in GATEWAY_TOOL_NAMES:
            return ctx.denied(
                "name must be an exact tool name returned by search", reason="bad_request"
            )
        inner_args = arguments.get("arguments") or {}
        if not isinstance(inner_args, dict):
            return ctx.denied("arguments must be an object", reason="bad_request")
        # Delegate to the normal path so RBAC/IP/HITL/cache/audit all apply and
        # the audit entry records the real tool that was called.
        return await self.call_tool(
            principal, inner_name, inner_args, protocol_version=protocol_version
        )

    # -- tools/call ---------------------------------------------------------

    async def call_tool(
        self,
        principal: AgentPrincipal,
        name: str,
        arguments: dict[str, Any],
        *,
        protocol_version: str | None = None,
    ) -> ToolCallOutcome:
        # Synthetic meta-tools for search exposure mode. Their names are not
        # namespaced (two "__"-parts) so they can never collide with a real
        # "{ws}__{mcp}__{tool}" name.
        if name == GATEWAY_SEARCH_TOOL:
            return await self._handle_search(
                principal, arguments, protocol_version=protocol_version
            )
        if name == GATEWAY_CALL_TOOL:
            return await self._handle_call_proxy(
                principal, arguments, name, protocol_version=protocol_version
            )

        parsed = _parse_tool_name(name)
        if parsed is None:
            return ToolCallContext(None, name, hash_args(arguments)).denied(
                f"tool not found: {name}", reason="unknown_tool"
            )
        ws_slug, mcp_slug_, tool_name = parsed

        handle = self.manager.handle_by_namespace(ws_slug, mcp_slug_)
        if handle is None or handle.mcp.workspace_id != principal.workspace_id:
            return ToolCallContext(None, name, hash_args(arguments)).denied(
                f"tool not found: {name}", reason="unknown_tool"
            )

        native = next((t for t in handle.tools if t.name == tool_name), None)
        if native is None:
            return ToolCallContext(handle.mcp.id, name, hash_args(arguments)).denied(
                f"tool not found: {name}", reason="unknown_tool"
            )

        hitl_approval_id: int | None = None
        hitl_data: dict[str, Any] | None = None
        tool_class = classify_tool_class(native)
        hitl_confirm_fallback = False
        forward_arguments = arguments

        async with self.db_factory() as db:
            agent = await get_agent_with_grants(db, principal.agent_id)
            if agent is None:
                return ToolCallContext(None, name).denied(
                    "unauthenticated", reason="unauthenticated"
                )
            grant = await resolve_grant(db, agent)
            ctx = ToolCallContext(
                handle.mcp.id,
                native.name,
                hash_args(arguments),
                grant.policy_version,
                tool_class=tool_class,
            )
            if not grant.allows(handle.mcp.id, native.name, tool_class):
                logger.warning(
                    "tool_call_denied",
                    extra={
                        "agent_id": principal.agent_id,
                        "agent_name": principal.agent_name,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "tool": name,
                        "reason": "no_permission",
                    },
                )
                return ctx.denied(f"tool not allowed: {name}", reason="no_permission")

            # IP restriction check (IP comes from the shared request context)
            client_ip = current_audit_context().ip
            if not grant.check_ip(client_ip):
                logger.warning(
                    "tool_call_denied",
                    extra={
                        "agent_id": principal.agent_id,
                        "agent_name": principal.agent_name,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "tool": name,
                        "reason": "ip_restricted",
                        "client_ip": client_ip,
                    },
                )
                return ctx.denied(f"tool not allowed from this IP: {name}", reason="ip_restricted")

            # Per-agent quota: counted in Postgres across all replicas, after
            # RBAC/IP resolution but before HITL/cache, so every permitted call
            # (including cache hits and HITL-gated calls) spends budget and an
            # over-quota call never reaches approval or execution. Unauthorized
            # attempts above do not consume quota. 0 = unlimited (no DB hit).
            quota_decision = await self._check_agent_quota(agent.id)
            if quota_decision is not None and not quota_decision.allowed:
                logger.warning(
                    "tool_call_denied",
                    extra={
                        "agent_id": principal.agent_id,
                        "agent_name": principal.agent_name,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "tool": name,
                        "reason": "quota_exceeded",
                        "quota_limit_per_minute": quota_decision.limit,
                        "quota_count": quota_decision.count,
                    },
                )
                return ctx.denied(
                    "tool call denied: agent tool-call quota exceeded "
                    f"({quota_decision.limit} calls per minute): {name}",
                    reason="quota_exceeded",
                )

            # HITL check - grant.requires_hitl() covers wildcard (whole-MCP)
            # permissions: a (mcp_id, "*") hitl entry must match any tool on
            # that MCP, which a plain membership test would miss (fail-open).
            hitl_webhook_url = None
            hitl_policy_id = None
            hitl_policy_name = None
            if grant.requires_hitl(handle.mcp.id, native.name, tool_class):
                # Find the policy with the webhook URL
                for policy in agent.policies:
                    if policy.workspace_id != agent.workspace_id:
                        continue
                    if not policy.hitl_webhook_url:
                        continue
                    for perm in policy.permissions:
                        if perm.requires_hitl and permission_matches(
                            perm, handle.mcp.id, native.name, tool_class
                        ):
                            hitl_webhook_url = policy.hitl_webhook_url
                            hitl_policy_id = policy.id
                            hitl_policy_name = policy.name
                            break
                    if hitl_webhook_url:
                        break
                if not hitl_webhook_url or not hitl_policy_id:
                    # HITL-when-configured (D5): no covering webhook, so the
                    # call proceeds only on an explicit top-level confirm=true.
                    # confirm is stripped before forwarding (upstream tools
                    # must not see the unknown arg) and the fallback is
                    # recorded on the outcome for the audit trail. Anything
                    # else denies coded.
                    if arguments.get("confirm") is True:
                        hitl_confirm_fallback = True
                        forward_arguments = {
                            key: value for key, value in arguments.items() if key != "confirm"
                        }
                        logger.info(
                            "hitl_confirm_fallback",
                            extra={
                                "agent_id": principal.agent_id,
                                "agent_name": principal.agent_name,
                                "workspace_id": principal.workspace_id,
                                "mcp_id": handle.mcp.id,
                                "mcp_name": handle.mcp.name,
                                "tool": native.name,
                                "tool_class": tool_class,
                            },
                        )
                    else:
                        logger.warning(
                            "tool_call_denied",
                            extra={
                                "agent_id": principal.agent_id,
                                "agent_name": principal.agent_name,
                                "workspace_id": principal.workspace_id,
                                "mcp_id": handle.mcp.id,
                                "mcp_name": handle.mcp.name,
                                "tool": name,
                                "reason": "hitl_confirm_required",
                            },
                        )
                        return ctx.denied(
                            "tool call denied: human approval required but no HITL "
                            f"webhook is configured; pass confirm=true to proceed: {name}",
                            reason="hitl_confirm_required",
                        )

            if hitl_webhook_url and hitl_policy_id:
                logger.info(
                    "hitl_triggered",
                    extra={
                        "agent_id": principal.agent_id,
                        "agent_name": principal.agent_name,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "tool": native.name,
                        "policy_id": hitl_policy_id,
                        "policy_name": hitl_policy_name or "",
                    },
                )
                hitl_approval_id = await self._create_hitl_approval(
                    db=db,
                    agent_id=agent.id,
                    workspace_id=principal.workspace_id,
                    policy_id=hitl_policy_id,
                    mcp_id=handle.mcp.id,
                    tool_name=native.name,
                    arguments=arguments,
                    webhook_url=hitl_webhook_url,
                    agent_name=agent.name,
                    mcp_name=handle.mcp.name,
                    policy_name=hitl_policy_name or "",
                )
                hitl_data = {
                    "handle": handle,
                    "native": native,
                    "arguments": arguments,
                    "mcp_id": handle.mcp.id,
                    "tool_name": native.name,
                }

        # If HITL was triggered, wait for approval outside the DB session
        if hitl_approval_id is not None and hitl_data is not None:
            return await self._wait_for_hitl_approval(
                approval_id=hitl_approval_id,
                handle=hitl_data["handle"],
                native=hitl_data["native"],
                arguments=hitl_data["arguments"],
                mcp_id=hitl_data["mcp_id"],
                tool_name=hitl_data["tool_name"],
                policy_version=grant.policy_version,
            )

        if not handle.connected:
            return ctx.unavailable(f"mcp '{handle.mcp.name}' is not connected")

        args_hash = ctx.args_hash
        # Confirm-gated calls are never served from (or stored to) the cache.
        cacheable = (
            self._cacheable(native) and self.cache_ttl_seconds > 0 and not hitl_confirm_fallback
        )
        key = (principal.agent_id, handle.mcp.id, native.name, args_hash)
        if cacheable:
            cached = await self.cache.get(key, scope=principal.workspace_id)
            if cached is not None:
                record_cache_hit(str(principal.workspace_id), handle.slug)
                logger.debug(
                    "cache_hit",
                    extra={
                        "agent_id": principal.agent_id,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "tool": native.name,
                    },
                )
                return ctx.ok(cached, cached=True)
            else:
                record_cache_miss(str(principal.workspace_id), handle.slug)
                logger.debug(
                    "cache_miss",
                    extra={
                        "agent_id": principal.agent_id,
                        "workspace_id": principal.workspace_id,
                        "mcp_id": handle.mcp.id,
                        "tool": native.name,
                    },
                )

        try:
            result = await self.manager.call_tool(handle, native.name, forward_arguments)
        except Exception as exc:  # noqa: BLE001  (errors surface to the agent as tool errors)
            logger.error(
                "tool_call_error",
                extra={
                    "agent_id": principal.agent_id,
                    "workspace_id": principal.workspace_id,
                    "mcp_id": handle.mcp.id,
                    "tool": native.name,
                    "error": str(exc),
                },
            )
            return ctx.error(
                f"tool call failed: {exc}", hitl_confirm_fallback=hitl_confirm_fallback
            )

        status = "error" if isinstance(result, CallToolResult) and result.is_error else "ok"
        if cacheable and status == "ok":
            await self.cache.set(key, result, scope=principal.workspace_id)
            logger.debug(
                "cache_store",
                extra={
                    "agent_id": principal.agent_id,
                    "workspace_id": principal.workspace_id,
                    "mcp_id": handle.mcp.id,
                    "tool": native.name,
                },
            )
        logger.info(
            "tool_call_completed",
            extra={
                "agent_id": principal.agent_id,
                "workspace_id": principal.workspace_id,
                "mcp_id": handle.mcp.id,
                "mcp_name": handle.mcp.name,
                "tool": native.name,
                "status": status,
                "cached": False,
            },
        )
        return ctx.outcome(result, status, hitl_confirm_fallback=hitl_confirm_fallback)

    async def _create_hitl_approval(
        self,
        db: Any,
        agent_id: int,
        workspace_id: int | None,
        policy_id: int,
        mcp_id: int,
        tool_name: str,
        arguments: dict[str, Any],
        webhook_url: str,
        agent_name: str,
        mcp_name: str,
        policy_name: str,
    ) -> int:
        """Create a HITL approval record and send webhook notification.

        Runs within an active DB session. Returns the approval ID.
        """
        args_hash = hash_args(arguments)
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self.hitl_timeout_seconds)

        approval = ToolApproval(
            agent_id=agent_id,
            policy_id=policy_id,
            mcp_id=mcp_id,
            tool_name=tool_name,
            arguments=arguments,
            args_hash=args_hash,
            status=ApprovalStatus.PENDING,
            webhook_url=webhook_url,
            expires_at=expires_at,
        )
        db.add(approval)
        await db.commit()
        await db.refresh(approval)

        # The request itself is an auditable event — decisions are recorded by
        # the approval callbacks, but a request that never gets a decision must
        # still leave a row in ClickHouse.
        await record_audit(
            operation="tool_approval_requested",
            workspace_id=workspace_id,
            details=details(
                approval_id=approval.id,
                agent_id=agent_id,
                agent_name=agent_name,
                mcp_id=mcp_id,
                mcp_name=mcp_name,
                tool_name=tool_name,
                policy_id=policy_id,
                policy_name=policy_name,
                args_hash=args_hash,
                expires_at=expires_at.isoformat(),
            ),
        )

        # Send webhook notification with one-time signed decision links: the
        # approval endpoints are unauthenticated, so the token (bound to id,
        # action and expiry) is the only thing authorizing a decision.
        base_url = self.public_base_url or "http://localhost:8000"
        approve_token = await sign_approval_token(
            db, approval_id=approval.id, action="approve", expires_at=expires_at
        )
        reject_token = await sign_approval_token(
            db, approval_id=approval.id, action="reject", expires_at=expires_at
        )
        approve_url = f"{base_url}/api/approvals/{approval.id}/approve?token={approve_token}"
        reject_url = f"{base_url}/api/approvals/{approval.id}/reject?token={reject_token}"

        await send_approval_request(
            webhook_url=webhook_url,
            approval_id=approval.id,
            agent_name=agent_name,
            tool_name=tool_name,
            mcp_name=mcp_name,
            policy_name=policy_name,
            arguments=arguments,
            ip_address=current_audit_context().ip,
            approve_url=approve_url,
            reject_url=reject_url,
            expires_at=expires_at.isoformat(),
        )

        logger.info(
            "hitl_approval_created",
            extra={
                "approval_id": approval.id,
                "agent_id": agent_id,
                "agent_name": agent_name,
                "mcp_id": mcp_id,
                "mcp_name": mcp_name,
                "tool": tool_name,
                "policy_id": policy_id,
                "policy_name": policy_name,
                "expires_at": expires_at.isoformat(),
            },
        )

        return approval.id

    async def _wait_for_hitl_approval(
        self,
        approval_id: int,
        handle: Any,
        native: Any,
        arguments: dict[str, Any],
        mcp_id: int,
        tool_name: str,
        policy_version: str | None = None,
    ) -> ToolCallOutcome:
        """Poll for HITL approval decision using fresh DB sessions.

        Does not hold a DB session during the polling wait.
        """
        ctx = ToolCallContext(mcp_id, tool_name, hash_args(arguments), policy_version)
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + self.hitl_timeout_seconds

        async def _fetch_approval(db: Any) -> ToolApproval | None:
            return await db.get(ToolApproval, approval_id)

        def _record_decision(status: str) -> None:
            record_hitl_approval(
                workspace=getattr(handle, "ws_slug", "") or "",
                status=status,
                duration=loop.time() - start,
            )

        while loop.time() < deadline:
            # Wake immediately when the decision lands on any replica (Postgres
            # NOTIFY); the timeout keeps a bounded fallback poll so a missed
            # notification cannot strand the caller.
            event = notifier.subscribe(approval_id)
            try:
                timeout = max(0.0, min(HITL_POLL_INTERVAL, deadline - loop.time()))
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except TimeoutError:
                pass
            finally:
                notifier.unsubscribe(approval_id, event)

            approval = await run_with_fresh_session(
                self.db_factory, _fetch_approval, operation_name="fetch HITL approval"
            )
            if approval is None:
                logger.error(
                    "hitl_approval_not_found",
                    extra={"approval_id": approval_id},
                )
                _record_decision("not_found")
                return ctx.error("approval record not found", reason="approval_not_found")

            if approval.status == ApprovalStatus.APPROVED:
                logger.info(
                    "hitl_approved",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                # Proceed with tool execution
                if handle.connected:
                    try:
                        result = await self.manager.call_tool(
                            handle,
                            tool_name,
                            arguments,
                        )
                        is_error = isinstance(result, CallToolResult) and result.is_error
                        status = "error" if is_error else "ok"
                        _record_decision("approved" if not is_error else "failed")
                        return ctx.outcome(result, status)
                    except Exception as exc:  # noqa: BLE001 - HITL errors surface as tool errors
                        logger.error(
                            "hitl_tool_call_error",
                            extra={
                                "approval_id": approval_id,
                                "mcp_id": mcp_id,
                                "tool": tool_name,
                                "error": str(exc),
                            },
                        )
                        # Mark approval as FAILED since tool execution failed after approval
                        await self._mark_approval_failed(approval_id, str(exc))
                        _record_decision("failed")
                        return ctx.error(f"tool call failed: {exc}")
                logger.warning(
                    "hitl_mcp_unavailable",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("unavailable")
                return ctx.unavailable("mcp is not connected after approval")
            elif approval.status == ApprovalStatus.REJECTED:
                logger.info(
                    "hitl_rejected",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                        "rejection_reason": approval.rejection_reason,
                    },
                )
                reason = approval.rejection_reason or "tool call rejected by approver"
                _record_decision("rejected")
                return ctx.denied(reason, reason="hitl_rejected")
            elif approval.status == ApprovalStatus.EXPIRED:
                logger.info(
                    "hitl_expired",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("expired")
                return ctx.denied("tool call approval timed out", reason="hitl_timeout")
            elif approval.status == ApprovalStatus.FAILED:
                logger.warning(
                    "hitl_approval_failed",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("failed")
                return ctx.error(
                    "previous tool execution failed after approval", reason="hitl_failed"
                )

        # Timeout - mark as expired
        async def _mark_expired(db: Any) -> None:
            # Only a still-pending row can expire. A concurrent approve/reject
            # on another replica must not be overwritten by this timeout.
            if await expire_pending_approval(db, approval_id):
                await db.commit()

        await run_with_fresh_session(
            self.db_factory, _mark_expired, operation_name="mark HITL approval expired"
        )

        logger.warning(
            "hitl_timeout",
            extra={
                "approval_id": approval_id,
                "mcp_id": mcp_id,
                "tool": tool_name,
            },
        )
        _record_decision("timeout")
        return ctx.denied("tool call approval timed out", reason="hitl_timeout")

    async def _mark_approval_failed(self, approval_id: int, error: str) -> None:
        """Mark a HITL approval as FAILED after tool execution error."""

        async def _update_approval(db: Any) -> None:
            approval = await db.get(ToolApproval, approval_id)
            if approval and approval.status == ApprovalStatus.APPROVED:
                approval.status = ApprovalStatus.FAILED
                await db.commit()

        await run_with_fresh_session(
            self.db_factory, _update_approval, operation_name="mark HITL approval failed"
        )

    @staticmethod
    def _cacheable(tool: types.Tool) -> bool:
        # Only readOnlyHint=True enables caching. idempotentHint must NOT:
        # idempotent means "safe to retry", not "read-only" — an idempotent
        # DELETE is still destructive, and idempotentHint=true alongside
        # destructiveHint=true is a real upstream combination. Spec-true
        # and simpler than guarding the idempotent path.
        return annotation_value(tool.annotations, "readOnlyHint") is True
