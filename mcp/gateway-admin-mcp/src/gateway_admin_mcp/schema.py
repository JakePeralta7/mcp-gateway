"""Shared argument schemas for tool registrations.

Keeping descriptions and constraints in one place means the MCP input schema
and the helper signatures cannot drift apart. mcp-gateway identifiers are
integers.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

WorkspaceId = Annotated[int, Field(description="Workspace id.", ge=1)]
GroupId = Annotated[int, Field(description="Group id.", ge=1)]
PolicyId = Annotated[int, Field(description="Policy id.", ge=1)]
AgentId = Annotated[int, Field(description="Agent id.", ge=1)]
McpId = Annotated[int, Field(description="MCP id.", ge=1)]
UserId = Annotated[int, Field(description="User id.", ge=1)]
SourceId = Annotated[int, Field(description="Skill source id.", ge=1)]
EntryId = Annotated[int, Field(description="Skill catalog entry id.", ge=1)]

Page = Annotated[int, Field(description="1-based page number.", ge=1)]
Limit = Annotated[
    int,
    Field(
        description=(
            "Maximum items to return (default 50). Values above MCP_GATEWAY_MAX_ROWS are"
            " clamped to that cap."
        ),
        ge=1,
    ),
]
Confirm = Annotated[
    bool,
    Field(description="Must be true to perform this destructive or hard-to-reverse operation."),
]

__all__ = [
    "AgentId",
    "Confirm",
    "EntryId",
    "GroupId",
    "Limit",
    "McpId",
    "Page",
    "PolicyId",
    "SourceId",
    "UserId",
    "WorkspaceId",
]
