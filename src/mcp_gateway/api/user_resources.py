"""User-facing, read-only access to workspace resources.

Every route is gated by ``require_workspace_role("member")`` so an OIDC user
can only read resources in workspaces they belong to. Superadmins bypass the
check. All write operations stay on the admin-only routers.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.audit_log import query_audit
from mcp_gateway.api.deps import get_runtime_snapshot
from mcp_gateway.api.schemas.agents import AgentOut
from mcp_gateway.api.schemas.audit_log import AuditListResultOut
from mcp_gateway.api.schemas.mcps import McpCatalogEntryOut, McpOut
from mcp_gateway.api.schemas.policies import PolicyOut
from mcp_gateway.api.services import (
    agent_out,
    catalog_entry_out,
    load_mcps,
    mcp_to_out,
    policy_out,
)
from mcp_gateway.auth.dependencies import require_workspace_role
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.db.models import Agent, Mcp, Policy
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.catalog import list_catalog

router = APIRouter(prefix="/api/workspaces", tags=["user-resources"])


@router.get("/{workspace_id}/mcp-catalog", response_model=list[McpCatalogEntryOut])
async def list_workspace_mcp_catalog(
    workspace_id: int,
    membership=Depends(require_workspace_role("member")),
) -> list[McpCatalogEntryOut]:
    """Read the MCP catalog from within a workspace the caller belongs to."""
    # Member view: strip header values (mirrors the redact_all MCP view
    # below) — a header may carry a literal credential members must not see.
    return [catalog_entry_out(entry, strip_headers=True) for entry in list_catalog()]


@router.get("/{workspace_id}/mcps", response_model=list[McpOut])
async def list_workspace_mcps(
    workspace_id: int,
    request: Request,
    membership=Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> list[McpOut]:
    """List MCPs configured in a workspace the caller belongs to.

    Member view: the admin representation only strips catalog-declared
    secrets, so redact every env value and header here instead.
    """
    stmt = (
        select(Mcp)
        .where(Mcp.workspace_id == workspace_id)
        .options(selectinload(Mcp.workspace))
        .order_by(Mcp.name)
    )
    mcps = (await db.execute(stmt)).scalars().all()
    return [await mcp_to_out(m, request, with_tools=True, redact_all=True) for m in mcps]


@router.get("/{workspace_id}/agents", response_model=list[AgentOut])
async def list_workspace_agents(
    workspace_id: int,
    membership=Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> list[AgentOut]:
    """List agents in a workspace the caller belongs to (no plaintext keys).

    The list itself is shared, but an agent's GUID/MCP URL is only returned
    to its owner (``membership`` is None for superadmins, who use the admin
    API): members manage their own agents via ``/api/user/agents`` and must
    not be able to enumerate anyone else's ``/mcp/{guid}`` URL here.
    """
    stmt = (
        select(Agent)
        .where(Agent.workspace_id == workspace_id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
        .order_by(Agent.name)
    )
    agents = (await db.execute(stmt)).scalars().all()
    own_user_id = membership.user_id if membership is not None else None
    return [
        agent_out(
            a,
            include_guid=own_user_id is not None and a.owner_user_id == own_user_id,
            reader=snapshot,
        )
        for a in agents
    ]


@router.get("/{workspace_id}/policies", response_model=list[PolicyOut])
async def list_workspace_policies(
    workspace_id: int,
    membership=Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> list[PolicyOut]:
    """List policies in a workspace the caller belongs to."""
    stmt = (
        select(Policy)
        .where(Policy.workspace_id == workspace_id)
        .options(
            selectinload(Policy.workspace),
            selectinload(Policy.permissions),
            selectinload(Policy.agents),
        )
        .order_by(Policy.name)
    )
    policies = (await db.execute(stmt)).scalars().all()
    mcps = await load_mcps(db, workspace_id)
    return [policy_out(p, mcps) for p in policies]


@router.get("/{workspace_id}/cache/stats")
async def workspace_cache_stats(
    workspace_id: int,
    request: Request,
    membership=Depends(require_workspace_role("member")),
) -> dict:
    """Cached tool-response entry count for a workspace the caller belongs to."""
    cache = request.app.state.tool_cache
    return {
        "entries": cache.size(scope=workspace_id),
        **cache.stats(scope=workspace_id),
    }


@router.get("/{workspace_id}/audit", response_model=AuditListResultOut)
async def list_workspace_audit(
    workspace_id: int,
    operation: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    dataset: str | None = None,
    category: str | None = None,
    action: str | None = None,
    mcp_id: int | None = None,
    tool: str | None = None,
    ts_from: int | None = None,
    ts_to: int | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    membership=Depends(require_workspace_role("member")),
) -> dict[str, Any]:
    """Audit rows for this workspace only — the path id is the sole scope."""
    result = await query_audit(
        workspace_id=workspace_id,
        operation=operation,
        status=status,
        severity=severity,
        dataset=dataset,
        category=category,
        action=action,
        mcp_id=mcp_id,
        tool=tool,
        ts_from=ts_from,
        ts_to=ts_to,
        limit=limit,
        offset=offset,
    )
    return dict(result)
