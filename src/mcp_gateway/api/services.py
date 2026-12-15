"""Shared service helpers for the admin and user-facing API routers.

These functions were extracted from the individual routers so serialization,
audit recording and membership mutations have a single definition.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.schemas.agents import AgentOut
from mcp_gateway.api.schemas.mcps import EnvVarOut, McpCatalogEntryOut, McpOut
from mcp_gateway.api.schemas.policies import (
    AllowedIPOut,
    PolicyAgentOut,
    PolicyOut,
    PolicyPermissionOut,
)
from mcp_gateway.api.schemas.workspaces import WorkspaceIn, WorkspaceMemberOut
from mcp_gateway.auth.key_reminders import rotation_reminder
from mcp_gateway.config import get_public_base_url
from mcp_gateway.db.models import Agent, Group, Mcp, Policy, User, Workspace, WorkspaceMember
from mcp_gateway.mcps.catalog import entry_config, get_catalog
from mcp_gateway.mcps.env_secrets import (
    config_with_stored_env,
    decrypt_env_from_storage,
    encrypted_env_names,
)
from mcp_gateway.mcps.handle import mcp_slug
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import ContainerConfig, ContainerStartFailed
from mcp_gateway.proxy.audit import details, record_audit


def get_manager(request: Request) -> McpManager:
    return request.app.state.manager


async def commit_refresh(db: AsyncSession, obj: object) -> None:
    await db.commit()
    await db.refresh(obj)


async def create_workspace_record(db: AsyncSession, body: WorkspaceIn) -> Workspace:
    """Validate workspace identity and insert a new workspace row.

    Shared by the admin and user-facing create routes so both enforce the same
    name/slug rules. The caller is responsible for auditing and for adding any
    membership rows (the admin route deliberately creates none).
    """
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="workspace name is required")

    name_clash = (
        await db.execute(select(Workspace).where(Workspace.name == name))
    ).scalar_one_or_none()
    if name_clash is not None:
        raise HTTPException(status_code=409, detail="workspace name already exists")

    slug = mcp_slug(name)
    if (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one_or_none():
        # Slugs are immutable (see update_workspace), so the name a workspace
        # was created with permanently reserves its slug even after a rename.
        raise HTTPException(
            status_code=409,
            detail="workspace slug already exists (slugs are fixed at creation and never change)",
        )

    ws = Workspace(name=name, slug=slug, description=body.description)
    db.add(ws)
    await commit_refresh(db, ws)
    return ws


def _mcp_url(agent_guid: str | None) -> str | None:
    if not agent_guid:
        return None
    base = get_public_base_url()
    return f"{base}/mcp/{agent_guid}"


def agent_policy_out(policy: Policy) -> PolicyOut:
    """Serialize the permissions loaded by the agent queries (no workspace/agents)."""
    return PolicyOut(
        id=policy.id,
        name=policy.name,
        description=policy.description,
        workspace_id=policy.workspace_id,
        created_at=policy.created_at,
        permissions=[
            PolicyPermissionOut(
                id=p.id,
                mcp_id=p.mcp_id,
                tool_name=p.tool_name,
                tool_class=getattr(p, "tool_class", None),
                requires_hitl=p.requires_hitl,
            )
            for p in policy.permissions
        ],
    )


def policy_out(policy: Policy, mcps: dict[int, str]) -> PolicyOut:
    """Serialize a policy with its workspace, agents and MCP names."""
    return PolicyOut(
        id=policy.id,
        name=policy.name,
        description=policy.description,
        workspace_id=policy.workspace_id,
        workspace_name=policy.workspace.name if policy.workspace else None,
        created_at=policy.created_at,
        permissions=[
            PolicyPermissionOut(
                id=p.id,
                mcp_id=p.mcp_id,
                mcp_name=mcps.get(p.mcp_id),
                tool_name=p.tool_name,
                tool_class=getattr(p, "tool_class", None),
                requires_hitl=p.requires_hitl,
            )
            for p in policy.permissions
        ],
        allowed_ips=[
            AllowedIPOut(label=ip["label"], cidr=ip["cidr"], enabled=ip.get("enabled", True))
            for ip in (policy.allowed_ips or [])
        ],
        hitl_webhook_url=policy.hitl_webhook_url,
        agents=[PolicyAgentOut(id=a.id, name=a.name, enabled=a.enabled) for a in policy.agents],
    )


def agent_out(agent: Agent, *, include_guid: bool = True) -> AgentOut:
    # Shared read views pass include_guid=False for agents the caller does not
    # own: the GUID is the /mcp/{guid} credential-bearing URL, so other users'
    # agents must not be enumerable there. Owners still see their own.
    guid = str(agent.guid) if agent.guid and include_guid else None
    # D9 reminder-only: key age keys off key_issued_at (set at creation and
    # rotation; alembic 0005 backfilled it from created_at). The fallback
    # only guards a NULL value and yields the same age post-backfill.
    # Agents have no expires_at column, so days_until_expiry stays None.
    issued_at = agent.key_issued_at or agent.created_at
    reminder = rotation_reminder(issued_at, None, datetime.now(UTC))
    return AgentOut(
        id=agent.id,
        name=agent.name,
        key_prefix=agent.key_prefix,
        workspace_id=agent.workspace_id,
        workspace_name=agent.workspace.name if agent.workspace else None,
        enabled=agent.enabled,
        revoked_at=agent.revoked_at,
        last_seen_at=agent.last_seen_at,
        created_at=agent.created_at,
        policies=[agent_policy_out(p) for p in agent.policies],
        auth_type=agent.auth_type,
        guid=guid,
        mcp_url=_mcp_url(guid),
        owner_user_id=agent.owner_user_id,
        owner_username=agent.owner.username if agent.owner else None,
        tool_exposure_mode=agent.tool_exposure_mode,
        age_days=reminder.age_days,
        days_until_expiry=reminder.days_until_expiry,
        rotation_due=reminder.rotation_due,
        rotation_reasons=list(reminder.reasons),
    )


async def load_policies(
    db: AsyncSession,
    policy_ids: list[int],
    workspace_id: int,
) -> list[Policy]:
    if not policy_ids:
        return []
    stmt = (
        select(Policy)
        .options(selectinload(Policy.permissions))
        .where(Policy.id.in_(policy_ids), Policy.workspace_id == workspace_id)
    )
    policies = (await db.execute(stmt)).scalars().all()
    found = {p.id for p in policies}
    missing = set(policy_ids) - found
    if missing:
        raise HTTPException(
            status_code=400,
            detail="one or more policies not found or not in this workspace",
        )
    return list(policies)


async def load_mcps(db: AsyncSession, workspace_id: int) -> dict[int, str]:
    mcps = (await db.execute(select(Mcp).where(Mcp.workspace_id == workspace_id))).scalars().all()
    return {p.id: p.name for p in mcps}


def catalog_entry_out(entry, *, strip_headers: bool = False) -> McpCatalogEntryOut:
    """Serialize a catalog entry for the MCP catalog views.

    ``strip_headers`` is for member-facing views (the workspace catalog
    route in ``user_resources.py``): a header value may be a literal
    credential rather than an ``${ENV}`` template, so members must never
    be echoed header values — the same strip-all pattern as the member
    ``redact_all`` view in ``_redact``. The default keeps admin views
    (and the admin catalog editor, a separate serializer) unchanged.
    """
    return McpCatalogEntryOut(
        key=entry.key,
        name=entry.name,
        description=entry.description,
        image=entry.image,
        command=list(entry.command),
        persistent=entry.persistent,
        data_path=entry.data_path,
        transport=entry.transport,
        container_port=entry.container_port,
        path=entry.path,
        publish=entry.publish,
        network=entry.network,
        disable_network=entry.disable_network,
        headers={} if strip_headers else dict(entry.headers),
        tool_annotations=dict(entry.tool_annotations),
        env=[
            EnvVarOut(
                name=v.name,
                description=v.description,
                required=v.required,
                default=v.default,
                secret=v.secret,
            )
            for v in entry.env
        ],
    )


def mcp_cfg(mcp: Mcp) -> ContainerConfig:
    """Resolve the launch spec; the catalog YAML is authoritative.

    Falls back to the DB snapshot only for MCPs whose catalog entry no longer
    exists, mirroring the manager's launch resolution.
    """
    if mcp.catalog_key:
        entry = get_catalog(mcp.catalog_key)
        if entry is not None:
            return entry_config(entry, decrypt_env_from_storage(mcp.env))
    # Snapshot env values are masked; the stored env (decrypted) is authoritative.
    return config_with_stored_env(ContainerConfig(**mcp.container_json), mcp.env)


def _persistence(mcp: Mcp) -> tuple[bool, str | None]:
    """Resolve persistence from the catalog entry; the YAML is authoritative."""
    if mcp.catalog_key:
        entry = get_catalog(mcp.catalog_key)
        if entry is not None:
            return entry.persistent, entry.data_path
    return mcp.persistent, mcp.data_path


async def _endpoint(manager: McpManager, mcp: Mcp, cfg: ContainerConfig, handle) -> str | None:
    """The URL the gateway dials for an http MCP, or ``None`` for stdio.

    Only resolvable once the container is running, since the published-port
    address mode reads the ephemeral host port back from docker.
    """
    if cfg.http is None or mcp.transport != "http" or handle is None:
        return None
    if not handle.container_name:
        return None
    try:
        return await manager.resolve_endpoint(cfg, handle.container_name)
    except ContainerStartFailed:
        # Container not up (or not publishing) yet: the port is unknown.
        return None


def _redact(
    cfg: ContainerConfig, mcp: Mcp, *, redact_all: bool = False
) -> tuple[ContainerConfig, list[str]]:
    """Strip secret values from a spec before it crosses the wire.

    Returns the sanitized config plus the names of secrets that do hold a
    value. Membership is computed from ``mcp.env`` (what the admin typed) rather
    than the merged config, so a catalog default never reports as "configured".

    Non-secret values are left visible: a URL or a timeout is worth proofreading
    before saving, and only redacting credentials is what keeps that possible.

    Member-facing views pass ``redact_all``: every env value and every http
    header is stripped (same masked shape — keys absent from the dict, names
    reported in the redacted list), because a plain workspace member has no
    business reading launch-spec values an admin typed, declared secret or not.

    Http headers are stripped in *every* view (not just member views): a
    header value may be a literal credential rather than an ``${ENV}``
    template, and no view may echo a literal header secret back out.
    """
    if redact_all:
        redacted_all = sorted(name for name, value in cfg.env.items() if value)
        update: dict[str, object] = {"env": {}}
        if cfg.http is not None:
            update["http"] = cfg.http.model_copy(update={"headers": {}})
        return cfg.model_copy(update=update), redacted_all
    entry = get_catalog(mcp.catalog_key) if mcp.catalog_key else None
    stored = mcp.env or {}
    # Catalog-declared secrets, plus any value still stored encrypted (the
    # entry may have been deleted or the flag flipped after it was sealed).
    secret_names = (entry.secret_env if entry is not None else frozenset()) | encrypted_env_names(
        stored
    )
    redacted = sorted(name for name in secret_names if stored.get(name))
    update = {}
    if secret_names:
        update["env"] = {k: v for k, v in cfg.env.items() if k not in secret_names}
    if cfg.http is not None and cfg.http.headers:
        update["http"] = cfg.http.model_copy(update={"headers": {}})
    if not update:
        return cfg, []
    return cfg.model_copy(update=update), redacted


async def mcp_to_out(
    mcp: Mcp, request: Request, with_tools: bool = False, *, redact_all: bool = False
) -> McpOut:
    manager = get_manager(request)
    handle = manager.handle(mcp.id)
    tools = [t.name for t in handle.tools] if handle is not None else []
    cfg = mcp_cfg(mcp)
    cfg, redacted_env = _redact(cfg, mcp, redact_all=redact_all)
    persistent, data_path = _persistence(mcp)
    diagnostic = None
    if handle is not None and handle.diagnostic_code:
        diagnostic = {
            "code": handle.diagnostic_code,
            "message": handle.diagnostic_message or handle.error or "",
            "phase": handle.phase,
            "status": "ok" if handle.status == "connected" else "error",
            "executable": cfg.image_ref(),
        }
    return McpOut(
        id=mcp.id,
        name=mcp.name,
        description=mcp.description,
        transport=mcp.transport,
        container=cfg,
        container_port=cfg.http.container_port if cfg.http else None,
        redacted_env=redacted_env,
        endpoint=await _endpoint(manager, mcp, cfg, handle),
        catalog_key=mcp.catalog_key,
        workspace_id=mcp.workspace_id,
        workspace_name=mcp.workspace.name if mcp.workspace else None,
        persistent=persistent,
        data_path=data_path,
        enabled=mcp.enabled,
        status=handle.status
        if handle is not None
        else ("disabled" if not mcp.enabled else "registered"),
        error=handle.error if handle is not None else None,
        phase=handle.phase
        if handle is not None
        else ("disabled" if not mcp.enabled else "registered"),
        diagnostic=diagnostic,
        next_retry_at=handle.reconnect_at if handle is not None else None,
        last_attempt_at=handle.started_at if handle is not None else None,
        tool_count=len(tools),
        tools=tools if with_tools else None,
        container_status=handle.container_status if handle is not None else None,
        last_seen=handle.last_seen if handle is not None else None,
        created_at=mcp.created_at,
        updated_at=mcp.updated_at,
    )


def _member_out(
    member: WorkspaceMember, user: User, group_names: dict[int, str] | None = None
) -> WorkspaceMemberOut:
    source_group_id = member.source_group_id
    return WorkspaceMemberOut(
        workspace_id=member.workspace_id,
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=member.role,
        joined_at=member.joined_at,
        source_group_id=source_group_id,
        source_group_name=(group_names or {}).get(source_group_id) if source_group_id else None,
    )


async def workspace_member_list(db: AsyncSession, workspace_id: int) -> list[WorkspaceMemberOut]:
    stmt = (
        select(WorkspaceMember, User)
        .join(User, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == workspace_id)
    )
    rows = (await db.execute(stmt)).all()
    group_ids = {m.source_group_id for m, _ in rows if m.source_group_id is not None}
    group_names: dict[int, str] = {}
    if group_ids:
        group_rows = (
            await db.execute(select(Group.id, Group.name).where(Group.id.in_(group_ids)))
        ).all()
        group_names = {group_id: name for group_id, name in group_rows}
    return [_member_out(member, user, group_names) for member, user in rows]


async def add_workspace_member_and_audit(
    db: AsyncSession,
    workspace_id: int,
    user_id: int,
    role: str,
) -> WorkspaceMemberOut:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    if (
        await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
        is not None
    ):
        raise HTTPException(status_code=409, detail="user is already a member of this workspace")

    member = WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=role)
    db.add(member)
    await commit_refresh(db, member)

    await record_audit(
        operation="workspace_member_added",
        workspace_id=workspace_id,
        details=details(
            workspace_id=workspace_id, user_id=user.id, username=user.username, role=role
        ),
    )
    return _member_out(member, user)


async def update_workspace_member_and_audit(
    db: AsyncSession,
    workspace_id: int,
    member: WorkspaceMember,
    user: User,
    role: str,
) -> WorkspaceMemberOut:
    previous_role = member.role
    member.role = role
    await commit_refresh(db, member)

    await record_audit(
        operation="workspace_member_updated",
        workspace_id=workspace_id,
        details=details(
            workspace_id=workspace_id,
            user_id=user.id,
            username=user.username,
            role=role,
            previous_role=previous_role,
        ),
    )
    return _member_out(member, user)


async def remove_workspace_member_and_audit(
    db: AsyncSession,
    workspace_id: int,
    user_id: int,
    member: WorkspaceMember,
    user: User | None,
) -> None:
    await db.delete(member)
    await db.commit()

    await record_audit(
        operation="workspace_member_removed",
        workspace_id=workspace_id,
        details=details(
            workspace_id=workspace_id, user_id=user_id, username=user.username if user else None
        ),
    )
