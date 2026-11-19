"""Pydantic schemas for the groups (teams) API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None

    @field_validator("name")
    @classmethod
    def name_valid(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v


class GroupOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class GroupMemberIn(BaseModel):
    user_id: int
    role: str = Field(default="member", pattern="^(owner|member)$")


class GroupMemberUpdate(BaseModel):
    role: str = Field(pattern="^(owner|member)$")


class GroupMemberOut(BaseModel):
    group_id: int
    user_id: int
    username: str
    display_name: str | None
    email: str | None
    role: str
    joined_at: datetime

    model_config = {"from_attributes": True}
