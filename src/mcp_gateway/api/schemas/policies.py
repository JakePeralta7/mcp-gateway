"""Pydantic schemas for the admin policies API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class AllowedIPIn(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    cidr: str = Field(min_length=1, max_length=64)
    enabled: bool = True


class AllowedIPOut(BaseModel):
    label: str
    cidr: str
    enabled: bool


class PolicyPermissionIn(BaseModel):
    mcp_id: int
    tool_name: str | None = None
    # Validated in the policies API (400, not 422) against read|write|
    # destructive; see api/policies._validate_tool_classes. Semantics:
    # tool_name set => exact grant (tool_class ignored for matching);
    # tool_name NULL + tool_class set => class grant; both NULL => legacy
    # whole-MCP wildcard.
    tool_class: str | None = None
    requires_hitl: bool = False


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    workspace_id: int
    permissions: list[PolicyPermissionIn] = Field(default_factory=list)
    allowed_ips: list[AllowedIPIn] = Field(default_factory=list)
    hitl_webhook_url: str | None = None
    agent_ids: list[int] = Field(default_factory=list)


class PolicyAgentOut(BaseModel):
    id: int
    name: str
    enabled: bool


class PolicyPermissionOut(BaseModel):
    id: int
    mcp_id: int
    mcp_name: str | None = None
    tool_name: str | None = None
    tool_class: str | None = None
    requires_hitl: bool = False


class PolicyOut(BaseModel):
    id: int
    name: str
    description: str | None
    workspace_id: int
    workspace_name: str | None = None
    created_at: datetime
    permissions: list[PolicyPermissionOut] = Field(default_factory=list)
    allowed_ips: list[AllowedIPOut] = Field(default_factory=list)
    hitl_webhook_url: str | None = None
    agents: list[PolicyAgentOut] = Field(default_factory=list)
