"""Admin API: policy + permission management."""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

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
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import Agent, Mcp, Policy, PolicyPermission, Workspace
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.catalog import load_catalog
from mcp_gateway.mcps.tool_annotations import TOOL_CLASSES
from mcp_gateway.proxy.rbac import (
    invalidate_grant_cache_for_agents,
    notify_grant_cache_invalidated,
)
from mcp_gateway.security.ssrf import check_webhook_url

router = APIRouter(
    prefix="/api/admin/policies", tags=["admin-policies"], dependencies=[Depends(require_admin)]
)

logger = logging.getLogger(__name__)


def _validate_cidr(cidr: str) -> None:
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        logger.warning("invalid CIDR rejected", exc_info=True)
        raise HTTPException(status_code=400, detail=f"invalid CIDR: {cidr!r}") from exc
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
        {
            "mcp_id": p.mcp_id,
            "tool_name": p.tool_name,
            "tool_class": getattr(p, "tool_class", None),
            "requires_hitl": p.requires_hitl,
        }
        for p in policy.permissions
    ]


async def _commit_audit_invalidate(
    db: AsyncSession,
    *,
    operation: str,
    workspace_id: int,
    audit_details: Callable[[], dict[str, Any]],
    agent_ids: Iterable[int] | Callable[[], Iterable[int]],
    after_commit: Callable[[], Awaitable[None]] | None = None,
    invalidate_before_audit: bool = False,
) -> None:
    """Shared post-commit tail for every policy mutation.

    Default order is the canonical commit -> audit -> invalidate
    (invalidate_before_audit=False). after_commit runs the site-specific
    refresh between the commit and the audit, exactly as the inline
    sequences did, so audit payloads (and the agent-id sets) are built
    from refreshed relationships. audit_details and callable agent_ids
    are likewise evaluated only after that refresh. The grant-cache
    invalidation stays post-commit: local first, then NOTIFY so other
    replicas drop their copies immediately (see proxy/rbac.py).

    invalidate_before_audit preserves the delete site's pre-helper order
    (commit -> invalidate -> notify -> audit) exactly; behavioural
    freezes permit no reordering there.
    """
    await db.commit()
    if after_commit is not None:
        await after_commit()

    async def _invalidate() -> None:
        resolved_agent_ids = agent_ids() if callable(agent_ids) else agent_ids
        ids = list(resolved_agent_ids)
        await invalidate_grant_cache_for_agents(ids)
        await notify_grant_cache_invalidated(db, ids)

    async def _audit() -> None:
        await record_audit(operation=operation, workspace_id=workspace_id, details=audit_details())

    if invalidate_before_audit:
        await _invalidate()
        await _audit()
    else:
        await _audit()
        await _invalidate()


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
    _validate_tool_classes(perms)
    if any(_is_whole_mcp_wildcard(p) for p in perms):
        keys = {
            mcp_id: catalog_key
            for mcp_id, catalog_key in (
                await db.execute(select(Mcp.id, Mcp.catalog_key).where(Mcp.id.in_(mcp_ids)))
            ).all()
        }
        catalog_keys = {key for key in keys.values() if key}
        db_high = set()
        if catalog_keys:
            db_high = set(
                (
                    await db.execute(
                        select(CatalogEntryRow.key).where(
                            CatalogEntryRow.key.in_(catalog_keys),
                            CatalogEntryRow.deleted.is_(False),
                            CatalogEntryRow.high_privilege.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
        high_keys = db_high | set(_shipped_high_privilege_keys_cached())
        high_privilege_mcp_ids = {mcp_id for mcp_id, key in keys.items() if key in high_keys}
        _reject_high_privilege_wildcards(perms, high_privilege_mcp_ids)


def _apply_permissions(db: AsyncSession, policy: Policy, perms: list[dict]) -> None:
    policy.permissions = [
        PolicyPermission(
            policy_id=policy.id,
            mcp_id=p["mcp_id"],
            tool_name=p["tool_name"],
            tool_class=p.get("tool_class"),
            requires_hitl=p.get("requires_hitl", False),
        )
        for p in perms
    ]


def _validate_allowed_ips(ips: list[dict]) -> None:
    for entry in ips:
        _validate_cidr(entry["cidr"])


_VALID_TOOL_CLASSES = frozenset(TOOL_CLASSES)
_shipped_high_privilege_keys: frozenset[str] | None = None


def _validate_tool_classes(perms: list[dict]) -> None:
    """tool_class, when set, must be read|write|destructive (400).

    Also rejects the ambiguous spelling tool_name='*' + tool_class: a class
    grant is defined as tool_name NULL + tool_class, and '*' is the legacy
    whole-MCP wildcard, so the combination would pass the high-privilege
    wildcard guardrail below while the matcher/resolver treat '*' as
    whole-MCP regardless of class. Reject the conflict at write time.
    """
    for perm in perms:
        tool_class = perm.get("tool_class")
        if tool_class is not None and tool_class not in _VALID_TOOL_CLASSES:
            raise HTTPException(
                status_code=400,
                detail="tool_class must be one of 'read', 'write', 'destructive' or omitted",
            )
        if tool_class is not None and perm.get("tool_name") == "*":
            raise HTTPException(
                status_code=400,
                detail=(
                    "tool_name '*' (legacy whole-MCP wildcard) cannot be combined "
                    "with tool_class: use tool_name null with tool_class for a "
                    "class grant, or omit tool_class for the legacy wildcard"
                ),
            )


def _is_whole_mcp_wildcard(perm: dict) -> bool:
    # tool_name NULL + tool_class NULL is the legacy whole-MCP wildcard;
    # '*' alone is its legacy spelling. A class grant (tool_class set) is
    # not a wildcard; '*' + tool_class is rejected in _validate_tool_classes.
    return perm.get("tool_name") in (None, "", "*") and not perm.get("tool_class")


def _reject_high_privilege_wildcards(perms: list[dict], high_privilege_mcp_ids: set[int]) -> None:
    """D5 guardrail: no whole-MCP wildcard rows for high-privilege MCPs.

    Write-time only: legacy rows already in the DB are untouched and keep
    matching (see proxy.rbac.permission_matches case (c)/(d)).
    """
    for perm in perms:
        if perm.get("mcp_id") in high_privilege_mcp_ids and _is_whole_mcp_wildcard(perm):
            raise HTTPException(
                status_code=400,
                detail=(
                    "whole-MCP wildcard grants are not allowed for this "
                    "high-privilege MCP: set tool_name for an exact grant "
                    "or tool_class (read|write|destructive) for a class grant"
                ),
            )


def _shipped_high_privilege_keys_cached() -> frozenset[str]:
    # Shipped YAML flags act as a floor: rows seeded before the
    # high_privilege column existed carry the migration default (false),
    # so the DB row alone would miss github/clickhouse/truenas/s3 until
    # the catalog row is re-saved.
    global _shipped_high_privilege_keys
    if _shipped_high_privilege_keys is None:
        _shipped_high_privilege_keys = frozenset(
            key for key, entry in load_catalog().items() if entry.high_privilege
        )
    return _shipped_high_privilege_keys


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

    async def _after_commit() -> None:
        await db.refresh(policy)
        await db.refresh(policy, attribute_names=["permissions", "agents"])

    await _commit_audit_invalidate(
        db,
        operation="policy_created",
        workspace_id=policy.workspace_id,
        audit_details=lambda: details(
            policy_id=policy.id,
            policy_name=policy.name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
        agent_ids=lambda: [a.id for a in policy.agents],
        after_commit=_after_commit,
    )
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
    if body.hitl_webhook_url:
        _validate_webhook_url(body.hitl_webhook_url)

    previous_agent_ids = {a.id for a in policy.agents}

    policy.name = body.name
    policy.description = body.description
    policy.allowed_ips = allowed_ips
    policy.hitl_webhook_url = body.hitl_webhook_url
    _apply_permissions(db, policy, perms)
    policy.agents = await _load_agents(db, body.agent_ids, policy.workspace_id)

    async def _after_commit() -> None:
        await db.refresh(policy, attribute_names=["permissions", "agents"])

    # Invalidate every agent that had OR now has this policy: agents removed
    # from the policy would otherwise keep their old grants until the TTL (M1).
    await _commit_audit_invalidate(
        db,
        operation="policy_updated",
        workspace_id=policy.workspace_id,
        audit_details=lambda: details(
            policy_id=policy.id,
            policy_name=policy.name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
        agent_ids=lambda: previous_agent_ids | {a.id for a in policy.agents},
        after_commit=_after_commit,
    )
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

    policy_name = policy.name
    _apply_permissions(db, policy, perms)

    async def _after_commit() -> None:
        await db.refresh(policy, attribute_names=["permissions"])

    await _commit_audit_invalidate(
        db,
        operation="policy_permissions_updated",
        workspace_id=policy.workspace_id,
        audit_details=lambda: details(
            policy_id=policy.id,
            policy_name=policy_name,
            workspace_id=policy.workspace_id,
            permissions=_permissions_payload(policy),
        ),
        agent_ids=lambda: [a.id for a in policy.agents],
        after_commit=_after_commit,
    )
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
    # Capture the affected agents before deletion: the policy row (and its
    # agent_ids) no longer exists once the delete commits.
    agent_ids = [a.id for a in policy.agents]
    await db.delete(policy)
    # Preserve the delete site's original tail order exactly
    # (commit -> invalidate -> notify -> audit); the other sites use the
    # canonical commit -> audit -> invalidate order.
    await _commit_audit_invalidate(
        db,
        operation="policy_deleted",
        invalidate_before_audit=True,
        workspace_id=workspace_id,
        audit_details=lambda: details(
            policy_id=policy_id, policy_name=policy_name, workspace_id=workspace_id
        ),
        agent_ids=agent_ids,
    )


def _validate_webhook_url(url: str) -> None:
    """SSRF-aware syntactic validation for HITL webhook URLs (H7)."""
    error = check_webhook_url(url)
    if error:
        raise HTTPException(status_code=400, detail=f"Invalid HITL webhook URL: {error}")
