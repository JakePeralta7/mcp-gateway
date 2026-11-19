"""Policy-based access control: resolve an agent's tool grants from the DB."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.db.models import Agent, Policy
from mcp_gateway.metrics import record_grant_cache_hit, record_grant_cache_miss

_ALL = "*"

# Grant cache: agent_id -> (expires_at, Grant)
_grant_cache: dict[int, tuple[float, Grant]] = {}
_grant_cache_lock: Any = None  # Will be set to asyncio.Lock on first use

# TTL cache: (ttl_value, fetched_at_monotonic) — refreshed at most every 60s
_ttl_cache: tuple[float, float] | None = None
_TTL_CACHE_TTL_SECONDS = 60.0


async def _get_grant_cache_lock() -> Any:
    global _grant_cache_lock
    if _grant_cache_lock is None:
        import asyncio
        _grant_cache_lock = asyncio.Lock()
    return _grant_cache_lock


async def _get_grant_cache_ttl(db: AsyncSession | None = None) -> float:
    """Get grant cache TTL from AppSetting or use default (300s).

    Cached for _TTL_CACHE_TTL_SECONDS to avoid DB query on every cache miss.
    """
    global _ttl_cache
    default_ttl = 300.0
    now = time.monotonic()

    if _ttl_cache is not None:
        ttl_value, fetched_at = _ttl_cache
        if now - fetched_at < _TTL_CACHE_TTL_SECONDS:
            return ttl_value

    if db is None:
        _ttl_cache = (default_ttl, now)
        return default_ttl

    try:
        from mcp_gateway.db.models import AppSetting
        row = await db.execute(select(AppSetting).where(AppSetting.key == "rbac_cache_ttl"))
        setting = row.scalar_one_or_none()
        if setting:
            ttl_value = float(setting.value)
            _ttl_cache = (ttl_value, now)
            return ttl_value
    except Exception:
        pass

    _ttl_cache = (default_ttl, now)
    return default_ttl


@dataclass(frozen=True)
class AllowedIPEntry:
    label: str
    cidr: str
    enabled: bool = True


@dataclass(frozen=True)
class AgentPrincipal:
    """Identity attached to an authenticated MCP request."""

    agent_id: int
    agent_name: str
    workspace_id: int | None = None


@dataclass(frozen=True)
class Grant:
    """Everything an agent may call: a set of (mcp_id, tool_name) pairs.

    `tool_name == "*"` grants the entire MCP. The effective permission is the
    union across all of the agent's policies.
    """

    agent_id: int
    agent_name: str
    allowed: frozenset[tuple[int, str]]
    hitl_tools: frozenset[tuple[int, str]] = field(default_factory=frozenset)
    allowed_ips: frozenset[AllowedIPEntry] = field(default_factory=frozenset)
    policy_version: str = ""

    def allows(self, mcp_id: int, tool_name: str) -> bool:
        return (mcp_id, tool_name) in self.allowed or (mcp_id, _ALL) in self.allowed

    def requires_hitl(self, mcp_id: int, tool_name: str) -> bool:
        return (mcp_id, tool_name) in self.hitl_tools or (mcp_id, _ALL) in self.hitl_tools

    def check_ip(self, agent_ip: str | None) -> bool:
        """Return True if the agent IP is allowed, or if no IP restrictions exist."""
        if not self.allowed_ips:
            return True
        if agent_ip is None:
            return False
        try:
            addr = ip_address(agent_ip)
        except ValueError:
            return False
        for entry in self.allowed_ips:
            if not entry.enabled:
                continue
            try:
                network = ip_network(entry.cidr, strict=False)
                if addr in network:
                    return True
            except ValueError:
                continue
        return False


async def get_agent_with_grants(db: AsyncSession, agent_id: int) -> Agent | None:
    stmt = (
        select(Agent)
        .options(selectinload(Agent.policies).selectinload(Policy.permissions))
        .where(Agent.id == agent_id)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _compute_policy_version(agent: Agent) -> str:
    """Compute a deterministic hash of the agent's effective policies.

    Changes to policy membership, permissions, or allowed_ips will change this
    version, ensuring the grant cache is invalidated and audit logs capture
    the policy state at decision time.
    """
    import hashlib

    parts: list[str] = []
    for policy in agent.policies:
        if policy.workspace_id != agent.workspace_id:
            continue
        # Policy identity + permissions + allowed_ips
        perm_keys = tuple(
            sorted(
                (p.mcp_id, p.tool_name if p.tool_name else _ALL, p.requires_hitl)
                for p in policy.permissions
            )
        )
        ip_keys = tuple(
            sorted(
                (ip.get("label", ""), ip.get("cidr", ""), ip.get("enabled", True))
                for ip in policy.allowed_ips or []
            )
        )
        parts.append(f"{policy.id}:{perm_keys}:{ip_keys}")
    combined = "|".join(sorted(parts))
    return hashlib.sha256(combined.encode()).hexdigest()[:16]


async def resolve_grant(db: AsyncSession, agent: Agent) -> Grant:
    # Check cache first
    lock = await _get_grant_cache_lock()
    async with lock:
        cached = _grant_cache.get(agent.id)
        if cached is not None:
            expires_at, grant = cached
            if expires_at > time.monotonic():
                record_grant_cache_hit(str(agent.workspace_id or ""))
                return grant
            else:
                del _grant_cache[agent.id]

    # Cache miss - compute grant
    record_grant_cache_miss(str(agent.workspace_id or ""))
    allowed: set[tuple[int, str]] = set()
    hitl_tools: set[tuple[int, str]] = set()
    allowed_ips: set[AllowedIPEntry] = set()
    for policy in agent.policies:
        if policy.workspace_id != agent.workspace_id:
            continue
        for perm in policy.permissions:
            key = (perm.mcp_id, perm.tool_name if perm.tool_name else _ALL)
            allowed.add(key)
            if perm.requires_hitl:
                hitl_tools.add(key)
        for ip_entry in policy.allowed_ips or []:
            allowed_ips.add(
                AllowedIPEntry(
                    label=ip_entry["label"],
                    cidr=ip_entry["cidr"],
                    enabled=ip_entry.get("enabled", True),
                )
            )
    policy_version = _compute_policy_version(agent)
    grant = Grant(
        agent_id=agent.id,
        agent_name=agent.name,
        allowed=frozenset(allowed),
        hitl_tools=frozenset(hitl_tools),
        allowed_ips=frozenset(allowed_ips),
        policy_version=policy_version,
    )

    # Store in cache
    async with lock:
        ttl = await _get_grant_cache_ttl(db)
        _grant_cache[agent.id] = (time.monotonic() + ttl, grant)

    return grant


async def invalidate_grant_cache(agent_id: int) -> None:
    """Invalidate the grant cache for a specific agent."""
    lock = await _get_grant_cache_lock()
    async with lock:
        _grant_cache.pop(agent_id, None)


async def invalidate_grant_cache_for_agents(agent_ids: Iterable[int]) -> None:
    """Invalidate the grant cache for several agents at once.

    Every mutation that can change a grant (policy membership/permissions/
    allowed_ips) must call this AFTER committing, so a stale grant cannot
    outlive the change by the cache TTL (M1).
    """
    lock = await _get_grant_cache_lock()
    async with lock:
        for agent_id in agent_ids:
            _grant_cache.pop(agent_id, None)


def clear_grant_cache() -> None:
    """Clear the entire grant cache."""
    _grant_cache.clear()
