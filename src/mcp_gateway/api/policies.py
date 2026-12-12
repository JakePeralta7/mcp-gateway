"""Admin API: policy + permission management."""

from __future__ import annotations

import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.schemas.policies import (
    PolicyIn,
    PolicyOut,
    PolicyPermissionIn,
)
from mcp_gateway.api.services import load_mcps, policy_out
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import Agent, Mcp, Policy, PolicyPermission, Workspace
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import details, record_audit
from mcp_gateway.proxy.rbac import (
    invalidate_grant_cache_for_agents,
    notify_grant_cache_invalidated,
)
from mcp_gateway.security.ssrf import check_webhook_url

router = APIRouter(
    prefix="/api/admin/policies", tags=["admin-policies"], dependencies=[Depends(require_admin)]
)


def _validate_cidr(cidr: str) -> None:
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid CIDR: {cidr!r} ({exc})") from exc
    if network.prefixlen == 0:
        raise HTTPException(status_code=400, detail=f"CIDR {cidr!r} is too broad (prefix /0)")


async def _policy_stmt(workspace_id: int):
    return (
        select(Policy)
        .where(Policy.workspace_id == workspace_id)
        .options(
            selectinload(Policy.workspace),
            selectinload(Policy.permissions),
            selectinload(Policy.agents),
        )
        .order_by(Policy.name)
    )


async def _load_policy(db: AsyncSession, policy_id: int) -> Policy | None:
    stmt = (
        select(Policy)
        .where(Policy.id == policy_id)
        .options(
            selectinload(Policy.workspace),
            selectinload(Policy.permissions),
            selectinload(Policy.agents),
        )
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _load_agents(db: AsyncSession, agent_ids: list[int], workspace_id: int) -> list[Agent]:
    if not agent_ids:
        return []
    stmt = select(Agent).where(
        Agent.id.in_(agent_ids),
        Agent.workspace_id == workspace_id,
    )
    return list((await db.execute(stmt)).scalars().all())


def _permissions_payload(policy: Policy) -> list[dict]:
    return [
        {"mcp_id": p.mcp_id, "tool_name": p.tool_name, "requires_hitl": p.requires_hitl}
        for p in policy.permissions
    ]


async def _validate_permissions(db: AsyncSession, workspace_id: int, perms: list[dict]) -> None:
    mcp_ids = {p["mcp_id"] for p in perms}
    if not mcp_ids:
        return
    found = set(
        (
            await db.execute(
                select(Mcp.id).where(Mcp.id.in_(mcp_ids), Mcp.workspace_id == workspace_id)
            )
        )
        .scalars()
        .all()
    )
    missing = mcp_ids - found
    if missing:
        # Do not leak which MCP IDs are missing (info disclosure risk)
        raise HTTPException(
            status_code=400,
            detail="one or more MCPs not found or not in this workspace",
        )


def _apply_permissions(db: AsyncSession, policy: Policy, perms: list[dict]) -> None:
    policy.permissions = [
        PolicyPermission(
            policy_id=policy.id,
            mcp_id=p["mcp_id"],
            tool_name=p["tool_name"],
            requires_hitl=p.get("requires_hitl", False),
        )
        for p in perms
    ]


def _validate_allowed_ips(ips: list[dict]) -> None:
    for entry in ips:
        _validate_cidr(entry["cidr"])


def _validate_hitl_webhook_requirement(perms: list[dict], webhook_url: str | None) -> None:
    """A permission requiring HITL needs a webhook to approve through.

    Without one the gatekeeper fails closed and denies every gated call, so
    reject the configuration at write time instead of stranding the agent.
    """
    if any(p.get("requires_hitl") for p in perms) and not webhook_url:
        raise HTTPException(
            status_code=400,
            detail="hitl_webhook_url is required when any permission requires_hitl",
        )


@router.get("", response_model=list[PolicyOut])
async def list_policies(
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
) -> list[PolicyOut]:
    policies = (await db.execute(await _policy_stmt(workspace_id))).scalars().all()
    mcps = await load_mcps(db, workspace_id)
    return [policy_out(p, mcps) for p in policies]


@router.post("", status_code=201, response_model=PolicyOut)
async def create_policy(
    body: PolicyIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> PolicyOut:
    workspace = await db.get(Workspace, body.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    clash = (
        await db.execute(
            select(Policy).where(Policy.name == body.name, Policy.workspace_id == body.workspace_id)
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="policy name already exists in workspace")

    perms = [p.model_dump() for p in body.permissions]
    await _validate_permissions(db, body.workspace_id, perms)

    allowed_ips = [ip.model_dump() for ip in body.allowed_ips]
    _validate_allowed_ips(allowed_ips)
    _validate_hitl_webhook_requirement(perms, body.hitl_webhook_url)

    if body.hitl_webhook_url:
        _validate_webhook_url(body.hitl_webhook_url)

    policy = Policy(
        name=body.name,
        description=body.description,
        workspace_id=body.workspace_id,
        allowed_ips=allowed_ips,
        hitl_webhook_url=body.hitl_webhook_url,
    )
    _apply_permissions(db, policy, perms)
    policy.agents = await _load_agents(db, body.agent_ids, body.workspace_id)
    db.add(policy)
    await db.commit()
    await db.refresh(policy)
    await db.refresh(policy, attribute_names=["permissions", "agents"])

    await record_audit(
        operation="policy_created",
        workspace_id=policy.workspace_id,
        details=details(
            policy_id=policy.id,
            policy_name=policy.name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
    )
    # Invalidate grant cache for all agents with this policy (post-commit),
    # locally and on every other replica via NOTIFY.
    agent_ids = [a.id for a in policy.agents]
    await invalidate_grant_cache_for_agents(agent_ids)
    await notify_grant_cache_invalidated(db, agent_ids)
    mcps = await load_mcps(db, policy.workspace_id)
    return policy_out(policy, mcps)


@router.get("/{policy_id}", response_model=PolicyOut)
async def get_policy(policy_id: int, db: AsyncSession = Depends(get_session)) -> PolicyOut:
    policy = await _load_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="policy not found")
    return policy_out(policy, await load_mcps(db, policy.workspace_id))


@router.put("/{policy_id}", response_model=PolicyOut)
async def update_policy(
    policy_id: int,
    body: PolicyIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> PolicyOut:
    policy = await _load_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="policy not found")
    if body.workspace_id != policy.workspace_id:
        raise HTTPException(status_code=400, detail="policy workspace is immutable")

    clash = (
        await db.execute(
            select(Policy).where(
                Policy.name == body.name,
                Policy.workspace_id == policy.workspace_id,
                Policy.id != policy_id,
            )
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="policy name already exists in workspace")

    perms = [p.model_dump() for p in body.permissions]
    await _validate_permissions(db, policy.workspace_id, perms)

    allowed_ips = [ip.model_dump() for ip in body.allowed_ips]
    _validate_allowed_ips(allowed_ips)
    _validate_hitl_webhook_requirement(perms, body.hitl_webhook_url)

    if body.hitl_webhook_url:
        _validate_webhook_url(body.hitl_webhook_url)

    previous_agent_ids = {a.id for a in policy.agents}

    policy.name = body.name
    policy.description = body.description
    policy.allowed_ips = allowed_ips
    policy.hitl_webhook_url = body.hitl_webhook_url
    _apply_permissions(db, policy, perms)
    policy.agents = await _load_agents(db, body.agent_ids, policy.workspace_id)
    await db.commit()
    await db.refresh(policy, attribute_names=["permissions", "agents"])

    await record_audit(
        operation="policy_updated",
        workspace_id=policy.workspace_id,
        details=details(
            policy_id=policy.id,
            policy_name=policy.name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
    )
    # Invalidate every agent that had OR now has this policy: agents removed
    # from the policy would otherwise keep their old grants until the TTL (M1).
    new_agent_ids = {a.id for a in policy.agents}
    await invalidate_grant_cache_for_agents(previous_agent_ids | new_agent_ids)
    await notify_grant_cache_invalidated(db, previous_agent_ids | new_agent_ids)
    return policy_out(policy, await load_mcps(db, policy.workspace_id))


@router.put("/{policy_id}/permissions", response_model=PolicyOut)
async def update_permissions(
    policy_id: int,
    permissions: list[PolicyPermissionIn],
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> PolicyOut:
    policy = await _load_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="policy not found")

    perms = [p.model_dump() for p in permissions]
    await _validate_permissions(db, policy.workspace_id, perms)
    _validate_hitl_webhook_requirement(perms, policy.hitl_webhook_url)

    policy_name = policy.name
    _apply_permissions(db, policy, perms)
    await db.commit()
    await db.refresh(policy, attribute_names=["permissions"])

    await record_audit(
        operation="policy_permissions_updated",
        workspace_id=policy.workspace_id,
        details=details(
            policy_id=policy.id,
            policy_name=policy_name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
    )
    # Invalidate grant cache for all agents with this policy (post-commit),
    # locally and on every other replica via NOTIFY.
    permission_agent_ids = [a.id for a in policy.agents]
    await invalidate_grant_cache_for_agents(permission_agent_ids)
    await notify_grant_cache_invalidated(db, permission_agent_ids)
    return policy_out(policy, await load_mcps(db, policy.workspace_id))


@router.delete("/{policy_id}", status_code=204)
async def delete_policy(
    policy_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    policy = await _load_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="policy not found")
    policy_name = policy.name
    workspace_id = policy.workspace_id
    # Invalidate grant cache for all agents with this policy (before deletion)
    agent_ids = [a.id for a in policy.agents]
    await db.delete(policy)
    await db.commit()
    await invalidate_grant_cache_for_agents(agent_ids)
    await notify_grant_cache_invalidated(db, agent_ids)

    await record_audit(
        operation="policy_deleted",
        workspace_id=workspace_id,
        details=details(policy_id=policy_id, policy_name=policy_name, workspace_id=workspace_id),
    )


def _validate_webhook_url(url: str) -> None:
    """SSRF-aware syntactic validation for HITL webhook URLs (H7)."""
    error = check_webhook_url(url)
    if error:
        raise HTTPException(status_code=400, detail=f"Invalid HITL webhook URL: {error}")
