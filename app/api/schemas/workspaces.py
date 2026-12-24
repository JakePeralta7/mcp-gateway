"""Pydantic schemas for the admin workspaces API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None

    @field_validator("name")
    @classmethod
    def name_valid(cls, v: str) -> str:
        return v.strip()


class WorkspaceOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# --- Workspace Members ---


class WorkspaceMemberIn(BaseModel):
    user_id: int
    role: str = Field(default="member", pattern="^(owner|admin|member)$")


class WorkspaceMemberUpdate(BaseModel):
    role: str = Field(pattern="^(owner|admin|member)$")


class WorkspaceMemberOut(BaseModel):
    workspace_id: int
    user_id: int
    username: str
    display_name: str | None
    email: str | None
    role: str
    joined_at: datetime
    # Set when the membership was materialised by a shared group. Such rows are
    # managed by group sync and must not be edited/removed individually.
    source_group_id: int | None = None
    source_group_name: str | None = None

    model_config = {"from_attributes": True}
