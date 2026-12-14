"""Pydantic schemas for user-facing workspace membership and sharing."""

from __future__ import annotations

from pydantic import BaseModel, Field


class InvitableUserOut(BaseModel):
    """A user that a workspace owner/admin can invite."""

    id: int
    username: str
    display_name: str | None = None
    email: str | None = None


class ShareGroupIn(BaseModel):
    group_id: int
    role: str = Field(default="member", pattern="^(owner|admin|member)$")


class TransferOwnershipBody(BaseModel):
    new_owner_id: int
