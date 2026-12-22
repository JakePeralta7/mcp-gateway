"""Pydantic schemas for the admin MCP management API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.mcps.runtime import ContainerConfig


class EnvVarOut(BaseModel):
    name: str
    description: str
    required: bool
    default: str | None = None
    secret: bool = False


class McpIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    catalog_key: str
    workspace_id: int
    enabled: bool = True
    env: dict[str, str] | None = None
    # Secret vars to drop on update. Secrets omitted from ``env`` keep their
    # stored value, so a form that never sees them cannot wipe them by accident;
    # clearing is always an explicit choice.
    clear_secrets: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def name_valid(cls, v: str) -> str:
        return v.strip()


class McpOut(BaseModel):
    id: int
    name: str
    description: str | None
    transport: str
    container: ContainerConfig
    catalog_key: str | None = None
    workspace_id: int
    workspace_name: str | None = None
    persistent: bool = False
    data_path: str | None = None
    enabled: bool
    status: str | None = None
    error: str | None = None
    phase: str | None = None
    diagnostic: dict[str, Any] | None = None
    next_retry_at: float | None = None
    last_attempt_at: float | None = None
    tool_count: int | None = None
    tools: list[str] | None = None
    container_status: str | None = None
    last_seen: float | None = None
    created_at: datetime
    updated_at: datetime
    endpoint: str | None = None
    container_port: int | None = None
    # Secret env vars that currently hold a value. Their values are stripped
    # from container.env entirely, so this is how the UI tells a set secret from
    # an unset one, and why the env count must add these on top.
    redacted_env: list[str] = Field(default_factory=list)


class McpCatalogEntryOut(BaseModel):
    key: str
    name: str
    description: str
    image: str
    command: list[str] = Field(default_factory=list)
    # Field order is part of the emitted ``required`` order of the inheriting
    # ``CatalogEntryOut`` response, so it is locked by
    # ``tests/static/test_catalog_schema_parity.py``.
    env: list[EnvVarOut] = Field(default_factory=list)
    persistent: bool = False
    data_path: str | None = None
    tool_annotations: dict[str, dict[str, bool]] = Field(default_factory=dict)
    transport: str = "stdio"
    container_port: int | None = None
    path: str = "/mcp"
    publish: bool = True
    network: str | None = None
    disable_network: bool = False
    headers: dict[str, str] = Field(default_factory=dict)
    high_privilege: bool = False


class McpDiagnosticOut(BaseModel):
    code: str
    message: str
    phase: str
    status: str
    executable: str | None = None
    container: dict[str, Any] | None = None


class McpPreflightOut(BaseModel):
    ok: bool
    diagnostic: McpDiagnosticOut
    executable_path: str | None = None
    started_at: float
    finished_at: float


class McpTestOut(BaseModel):
    ok: bool
    tools: list[str] = Field(default_factory=list)
    diagnostic: McpDiagnosticOut


class McpToolOut(BaseModel):
    """One downstream tool's safe inventory row.

    Descriptions are bounded upstream text; hints are the four boolean
    annotations only (never the raw annotations object), and the input schema
    is an optional bounded slice of the tool's JSON Schema.
    """

    name: str
    title: str | None = None
    description: str | None = None
    tool_class: str = Field(description="D5 class: read, write or destructive.")
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None
    input_schema: dict[str, Any] | None = None
    input_schema_bytes: int | None = None
    input_schema_truncated: bool = False


class McpToolsOut(BaseModel):
    """Bounded tool inventory for one configured MCP.

    ``connected=false`` is a normal 200 answer with an honest ``reason`` (the
    MCP may be disabled, failed, or owned by another replica), so the UI can
    explain the state instead of showing a transport error.
    """

    mcp_id: int
    mcp_name: str
    workspace_id: int
    workspace_name: str | None = None
    status: str
    connected: bool
    reason: str | None = None
    total: int = Field(description="Tools matching the filter before pagination.")
    returned: int
    offset: int
    schema_included: bool
    schema_truncated: bool
    tools: list[McpToolOut] = Field(default_factory=list)


class McpConnectionEventOut(BaseModel):
    id: int
    mcp_id: int
    ts: datetime
    operation: str
    status: str
    phase: str
    code: str
    message: str
    duration_ms: int | None = None
    tool_count: int | None = None
    retry_at: datetime | None = None

    model_config = {"from_attributes": True}
