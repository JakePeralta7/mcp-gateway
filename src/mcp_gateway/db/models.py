from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from mcp_gateway.db.base import Base
from mcp_gateway.db.enums import (
    ApprovalStatus,
    AuthType,
    MCPEventPhase,
    MCPEventStatus,
)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    mcps: Mapped[list[Mcp]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    agents: Mapped[list[Agent]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    policies: Mapped[list[Policy]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    members: Mapped[list[WorkspaceMember]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    group_shares: Mapped[list[WorkspaceGroup]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    skill_entries: Mapped[list[SkillCatalogEntry]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class Group(Base):
    """A team/group of users; workspaces can be shared with a group at once."""

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    members: Mapped[list[GroupMember]] = relationship(
        back_populates="group", cascade="all, delete-orphan"
    )
    workspace_memberships: Mapped[list[WorkspaceMember]] = relationship(
        back_populates="source_group"
    )
    workspace_shares: Mapped[list[WorkspaceGroup]] = relationship(
        back_populates="group", cascade="all, delete-orphan"
    )


class WorkspaceGroup(Base):
    """Records that a Group is shared with a Workspace at a given role."""

    __tablename__ = "workspace_groups"

    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20), default="member", nullable=False)

    workspace: Mapped[Workspace] = relationship(back_populates="group_shares")
    group: Mapped[Group] = relationship(back_populates="workspace_shares")


class GroupMember(Base):
    """Membership of a user in a group.

    Group roles are intentionally simple: ``owner`` (can manage membership)
    and ``member``. Workspace-level roles are separate and stored in
    ``WorkspaceMember``.
    """

    __tablename__ = "group_members"

    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20), default="member", nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    group: Mapped[Group] = relationship(back_populates="members")
    user: Mapped[User] = relationship(back_populates="group_memberships")


class WorkspaceMember(Base):
    """Many-to-many relationship between Users and Workspaces with role.

    When ``source_group_id`` is set, this membership was created via a Group
    and should be kept in sync as group membership changes. Users added
    individually have ``source_group_id = NULL``.
    """

    __tablename__ = "workspace_members"

    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20), default="member", nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), nullable=True, index=True
    )

    workspace: Mapped[Workspace] = relationship(back_populates="members")
    user: Mapped[User] = relationship(back_populates="workspace_memberships")
    source_group: Mapped[Group | None] = relationship(back_populates="workspace_memberships")


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    sessions: Mapped[list[AdminSession]] = relationship(
        back_populates="admin_user", cascade="all, delete-orphan"
    )


class SetupState(Base):
    """Singleton row (id=1) holding the first-admin setup-token state.

    Only the SHA-256 hash of the single-use setup token is stored (never
    the plaintext). ``attempts`` counts consecutive failed bootstrap token
    presentations under the global budget; reaching the budget clears
    ``token_hash``. Every app start while no admin exists rotates in a
    fresh token (replacing any live hash and resetting ``attempts``), so
    a restarted gateway re-mints regardless. A successful first-admin
    creation (API or operator CLI) also clears both fields, closing the
    setup path permanently.
    """

    __tablename__ = "setup_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AdminSession(Base):
    __tablename__ = "admin_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    admin_user_id: Mapped[int] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    admin_user: Mapped[AdminUser] = relationship(back_populates="sessions")


class User(Base):
    """OIDC-authenticated web UI user."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    oidc_subject: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    display_name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    sessions: Mapped[list[UserSession]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    agents: Mapped[list[Agent]] = relationship(back_populates="owner")
    workspace_memberships: Mapped[list[WorkspaceMember]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    group_memberships: Mapped[list[GroupMember]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped[User] = relationship(back_populates="sessions")


class CatalogState(Base):
    """Singleton revision for catalog writes and cross-replica notifications."""

    __tablename__ = "catalog_state"

    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class McpCatalogEntry(Base):
    """A catalog preset, stored in Postgres and editable from the admin UI.

    Shipped YAML entries are seeded once on first boot; after that the database
    is authoritative. ``deleted`` is a tombstone so a seeded entry stays deleted
    across restarts instead of being re-seeded.
    """

    __tablename__ = "mcp_catalog_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    image: Mapped[str] = mapped_column(String(500), nullable=False)
    command: Mapped[list[str]] = mapped_column(JSONB, default=lambda: [], nullable=False)
    env: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=lambda: [], nullable=False)
    persistent: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    data_path: Mapped[str | None] = mapped_column(String(500))
    tool_annotations: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=lambda: {}, nullable=False
    )
    transport: Mapped[str] = mapped_column(String(16), default="stdio", nullable=False)
    container_port: Mapped[int | None] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(200), default="/mcp", nullable=False)
    publish: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    network: Mapped[str | None] = mapped_column(String(255))
    disable_network: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    headers: Mapped[dict[str, str]] = mapped_column(JSONB, default=lambda: {}, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="custom", nullable=False)
    seed_hash: Mapped[str | None] = mapped_column(String(64))
    deleted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False, index=True
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SkillCatalogState(Base):
    """Singleton revision for skill catalog writes and cross-replica notifications."""

    __tablename__ = "skill_catalog_state"

    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkillCatalogEntry(Base):
    """One hosted skill, owned by a workspace and optionally globally visible.

    ``workspace_id`` is the RBAC owner: deleting the workspace cascades to the
    skill and its files. ``is_global`` is an independent visibility flag: global
    skills are served by the global catalog and every workspace catalog. Entries
    serving the same catalog scope share a token.

    The token is a bearer credential because clients send plain GETs with no auth
    headers. Deletes are tombstones so a rotated/deleted catalog stays gone.
    """

    __tablename__ = "skill_catalog_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_global: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    catalog_token: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    deleted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False, index=True
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    files: Mapped[list[SkillCatalogFile]] = relationship(
        back_populates="entry", cascade="all, delete-orphan"
    )
    workspace: Mapped[Workspace] = relationship(back_populates="skill_entries")


class SkillCatalogFile(Base):
    """An auxiliary file belonging to a hosted skill (``SKILL.md`` is inline)."""

    __tablename__ = "skill_catalog_files"
    __table_args__ = (UniqueConstraint("entry_id", "path", name="uq_skill_file_entry_path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("skill_catalog_entries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    digest: Mapped[str] = mapped_column(String(71), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)

    entry: Mapped[SkillCatalogEntry] = relationship(back_populates="files")


class Mcp(Base):
    __tablename__ = "mcps"
    __table_args__ = (UniqueConstraint("name", "workspace_id", name="uq_mcp_name_workspace"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    transport: Mapped[str] = mapped_column(String(32), default="stdio", nullable=False)
    container_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=lambda: {}, nullable=False
    )
    env: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=lambda: {}, nullable=True
    )
    catalog_key: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    persistent: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    data_path: Mapped[str | None] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    workspace: Mapped[Workspace] = relationship(back_populates="mcps")
    connection_events: Mapped[list[McpConnectionEvent]] = relationship(
        back_populates="mcp", cascade="all, delete-orphan"
    )


class McpRuntimeLease(Base):
    """Ownership record for a downstream MCP's runtime (one active owner).

    Only the replica that renews a lease may start/stop that MCP's container
    and hold its process-local client session. A lease expires automatically
    so a crashed owner does not block the MCP forever.
    """

    __tablename__ = "mcp_runtime_leases"

    mcp_id: Mapped[int] = mapped_column(
        ForeignKey("mcps.id", ondelete="CASCADE"), primary_key=True
    )
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class McpConnectionEvent(Base):
    __tablename__ = "mcp_connection_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    mcp_id: Mapped[int] = mapped_column(
        ForeignKey("mcps.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    operation: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[MCPEventStatus] = mapped_column(
        Enum(
            "ok",
            "error",
            name="mcpeventstatus",
            native_enum=True,
            create_type=False,
            validate_strings=True,
        ),
        nullable=False,
        index=True,
    )
    phase: Mapped[MCPEventPhase] = mapped_column(
        Enum(
            "preflight",
            "image_pull",
            "run",
            "initialize",
            "list_tools",
            "connected",
            "disconnected",
            name="mcpeventphase",
            native_enum=True,
            create_type=False,
            validate_strings=True,
        ),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    tool_count: Mapped[int | None] = mapped_column(Integer)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    mcp: Mapped[Mcp] = relationship(back_populates="connection_events")


class Agent(Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("name", "workspace_id", name="uq_agent_name_workspace"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    guid: Mapped[str] = mapped_column(
        String(36), unique=True, nullable=False, index=True,
        default=lambda: str(uuid4()),
    )
    auth_type: Mapped[AuthType] = mapped_column(
        Enum(
            "api_key",
            "oauth2",
            "oidc",
            name="authtype",
            native_enum=True,
            create_type=False,
            validate_strings=True,
        ),
        nullable=False,
        default="api_key",
    )
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    oidc_subject: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True, index=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    # Tool exposure: "full" | "search"; null inherits the global default
    # (tool_exposure_mode in Settings). Full advertises the whole catalog, search
    # advertises only the gateway search/call meta-tools.
    tool_exposure_mode: Mapped[str | None] = mapped_column(String(16))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    workspace: Mapped[Workspace] = relationship(back_populates="agents")
    policies: Mapped[list[Policy]] = relationship(
        secondary="agent_policies", back_populates="agents"
    )
    owner: Mapped[User | None] = relationship(back_populates="agents")


class Policy(Base):
    __tablename__ = "policies"
    __table_args__ = (UniqueConstraint("name", "workspace_id", name="uq_policy_name_workspace"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    allowed_ips: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=lambda: [], nullable=False
    )
    hitl_webhook_url: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    workspace: Mapped[Workspace] = relationship(back_populates="policies")
    agents: Mapped[list[Agent]] = relationship(
        secondary="agent_policies", back_populates="policies"
    )
    permissions: Mapped[list[PolicyPermission]] = relationship(
        back_populates="policy", cascade="all, delete-orphan"
    )


agent_policies = Table(
    "agent_policies",
    Base.metadata,
    Column("agent_id", ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
    Column("policy_id", ForeignKey("policies.id", ondelete="CASCADE"), primary_key=True),
)


class PolicyPermission(Base):
    __tablename__ = "policy_permissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    policy_id: Mapped[int] = mapped_column(
        ForeignKey("policies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mcp_id: Mapped[int] = mapped_column(
        ForeignKey("mcps.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tool_name: Mapped[str | None] = mapped_column(String(200))
    requires_hitl: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    policy: Mapped[Policy] = relationship(back_populates="permissions")


class ToolApproval(Base):
    __tablename__ = "tool_approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    policy_id: Mapped[int] = mapped_column(
        ForeignKey("policies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mcp_id: Mapped[int] = mapped_column(
        ForeignKey("mcps.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tool_name: Mapped[str] = mapped_column(String(200), nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(
            "pending",
            "approved",
            "rejected",
            "expired",
            "failed",
            name="approvalstatus",
            native_enum=True,
            create_type=False,
            validate_strings=True,
        ),
        default="pending",
        server_default=text("'pending'::approvalstatus"),
        nullable=False,
        index=True,
    )
    webhook_url: Mapped[str] = mapped_column(String(500), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(100))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    agent: Mapped[Agent] = relationship()
    policy: Mapped[Policy] = relationship()
    mcp: Mapped[Mcp] = relationship()


class AppSetting(Base):
    """Key/value store for runtime-managed values (e.g. signing keys).

    Plain strings only — no enum, so the e2e conftest enum-reset block does not
    need to know about it.

    Deprecated: new runtime configuration lives in :class:`AppConfig` /
    :class:`AppSecret`. This table remains only for the legacy settings API.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AppConfig(Base):
    """Typed application configuration; the DB is the runtime source of truth.

    ``value`` is JSON so booleans/numbers/lists keep their type. ``revision`` is
    the per-key optimistic-concurrency token; every successful write advances
    the global :class:`ConfigState` revision as well.
    """

    __tablename__ = "app_config"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AppSecret(Base):
    """Envelope-encrypted secret. Plaintext is never stored or returned.

    ``ciphertext`` is a versioned, base64-encoded envelope produced by
    :mod:`mcp_gateway.secrets`. ``hint`` is a non-sensitive display string
    (e.g. ``"abcd…wxyz"``) so the UI can show which key is configured without
    revealing its value.
    """

    __tablename__ = "app_secrets"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    hint: Mapped[str | None] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ConfigState(Base):
    """Singleton row (id=1) holding the global config revision.

    Every config/secret mutation increments ``revision`` inside the same
    transaction. Writers pass the expected revision so concurrent admins cannot
    silently overwrite each other; subscribers use it to detect changes.
    """

    __tablename__ = "config_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RateLimitCounter(Base):
    """Postgres-backed fixed-window rate-limit counters (shared across replicas).

    One row per (scope, key, window_start): ``scope`` names the policy (an auth
    endpoint path, or ``agent_tool_calls``), ``key`` is the client IP or the
    agent's DB id as a string, and ``window_start`` is the aligned window epoch
    in seconds. Increments are a single atomic upsert, so every replica counts
    against the same budget and counters survive restarts. ``expires_at`` marks
    the end of the window; expired rows are deleted opportunistically on upsert.
    """

    __tablename__ = "rate_limit_counters"
    __table_args__ = (
        Index("ix_rate_limit_counters_scope_expires_at", "scope", "expires_at"),
    )

    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TrustedCA(Base):
    __tablename__ = "trusted_cas"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )