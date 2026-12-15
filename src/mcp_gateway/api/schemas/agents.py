"""Pydantic schemas for the admin agents API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.api.schemas.policies import PolicyOut


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    workspace_id: int
    policy_ids: list[int] | None = None
    enabled: bool = True
    auth_type: Literal["api_key", "oidc"] = "api_key"
    owner_user_id: int | None = None
    # Immutable OIDC `sub` to bind this agent to. When unset, OidcStrategy
    # falls back to the owner's subject (then to the legacy username match).
    oidc_subject: str | None = Field(default=None, max_length=255)
    # "full" advertises the whole tool catalog; "search" advertises only the
    # gateway search/call meta-tools. None = follow the global default.
    tool_exposure_mode: Literal["full", "search"] | None = None

    @field_validator("name")
    @classmethod
    def name_valid(cls, v: str) -> str:
        return v.strip()

    @field_validator("oidc_subject")
    @classmethod
    def oidc_subject_normalized(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip() or None

    @field_validator("owner_user_id")
    @classmethod
    def owner_required_for_oidc(cls, v: int | None, info) -> int | None:
        auth_type = info.data.get("auth_type")
        if auth_type == "oidc" and v is None:
            raise ValueError("owner_user_id is required when auth_type is 'oidc'")
        return v


class AgentOut(BaseModel):
    id: int
    name: str
    key_prefix: str
    workspace_id: int
    workspace_name: str | None = None
    enabled: bool
    revoked_at: datetime | None = None
    last_seen_at: datetime | None = None
    created_at: datetime
    policies: list[PolicyOut] = Field(default_factory=list)
    auth_type: str = "api_key"
    guid: str | None = None
    mcp_url: str | None = None
    owner_user_id: int | None = None
    owner_username: str | None = None
    oidc_subject: str | None = None
    tool_exposure_mode: str | None = None
    # Rotation-reminder facts (D9, reminder-only; see auth/key_reminders.py).
    # Additive with defaults so older constructors/fixtures stay valid.
    age_days: int = 0
    days_until_expiry: int | None = None
    rotation_due: bool = False
    rotation_reasons: list[str] = Field(default_factory=list)


class AgentCreateOut(AgentOut):
    api_key: str


class AgentPermissionPreview(BaseModel):
    mcp_id: int
    mcp_name: str
    tools: list[str]
