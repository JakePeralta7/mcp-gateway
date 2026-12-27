"""Policy-based access control: resolve an agent's tool grants from the DB.

Grant resolution, the process-local grant cache and cross-replica invalidation
live in the neutral :mod:`app.grants` module so both the admin API and the MCP
proxy can use them without ``app.api`` importing ``app.proxy``. This module
keeps the policy matcher and proxy principal type and re-exports the historical
grant names for proxy callers and tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Agent, Policy
from app.grants import _DEFAULT_GRANT_CACHE_TTL as _DEFAULT_GRANT_CACHE_TTL
from app.grants import GRANT_INVALIDATION_CHANNEL as GRANT_INVALIDATION_CHANNEL
from app.grants import AllowedIPEntry as AllowedIPEntry
from app.grants import Grant as Grant
from app.grants import GrantCache as GrantCache
from app.grants import GrantCacheNotifier as GrantCacheNotifier
from app.grants import _default_grant_cache as _default_grant_cache
from app.grants import _get_grant_cache_ttl as _get_grant_cache_ttl
from app.grants import _notification_payload as _notification_payload
from app.grants import _parse_notification_payload as _parse_notification_payload
from app.grants import grant_notifier as grant_notifier
from app.grants import invalidate_grant_cache as invalidate_grant_cache
from app.grants import invalidate_grant_cache_for_agents as invalidate_grant_cache_for_agents
from app.grants import notify_grant_cache_invalidated as notify_grant_cache_invalidated
from app.grants import resolve_grant as resolve_grant

_ALL = "*"


def permission_matches(
    perm: Any, mcp_id: int, tool_name: str, tool_class: str | None = None
) -> bool:
    """Whether one PolicyPermission row grants (mcp_id, tool_name) (D5).

    Single matcher shared by grant resolution and the gatekeeper HITL
    webhook lookup: (a) exact tool_name match (any tool_class), (b)
    tool_name NULL + tool_class equal to the tool's classified class,
    (c) legacy tool_name NULL + tool_class NULL (whole-MCP wildcard),
    (d) legacy '*' tool_name (whole-MCP wildcard; tool_class ignored).

    '*' + tool_class cannot be created via the policies API anymore (400);
    a pre-existing legacy row with that spelling keeps whole-MCP semantics
    here and in resolve_grant, so matcher and resolver agree.
    """
    if getattr(perm, "mcp_id", None) != mcp_id:
        return False
    perm_tool_name = getattr(perm, "tool_name", None)
    if perm_tool_name == _ALL:
        return True
    if perm_tool_name:
        return perm_tool_name == tool_name
    perm_tool_class = getattr(perm, "tool_class", None)
    if perm_tool_class is None:
        return True
    return tool_class is not None and perm_tool_class == tool_class


@dataclass(frozen=True)
class AgentPrincipal:
    """Identity attached to an authenticated MCP request."""

    agent_id: int
    agent_name: str
    workspace_id: int | None = None


async def get_agent_with_grants(db: AsyncSession, agent_id: int) -> Agent | None:
    stmt = (
        select(Agent)
        .options(selectinload(Agent.policies).selectinload(Policy.permissions))
        .where(Agent.id == agent_id)
    )
    return (await db.execute(stmt)).scalar_one_or_none()
