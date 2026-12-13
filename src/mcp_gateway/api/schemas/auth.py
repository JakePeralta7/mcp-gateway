"""Pydantic schemas for authentication (bootstrap, login, me)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.auth.passwords import MIN_ADMIN_PASSWORD_LENGTH, validate_new_admin_password


class LoginIn(BaseModel):
    login: str = Field(min_length=1)
    password: str = Field(min_length=1)


class BootstrapIn(BaseModel):
    username: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=MIN_ADMIN_PASSWORD_LENGTH, max_length=200)
    # None (omitted) is a token rejection (403), not a schema error: the
    # handler counts missing-token presentations against the attempt budget.
    setup_token: str | None = None

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        if not v.strip() or any(ch.isspace() for ch in v):
            raise ValueError("username must not be empty or contain spaces")
        return v.strip()

    @field_validator("password")
    @classmethod
    def password_allowed(cls, v: str) -> str:
        validate_new_admin_password(v)
        return v


class BootstrapStatusOut(BaseModel):
    needs_bootstrap: bool
    setup_completed: bool = False
    # True iff a setup token is required to bootstrap (needs_bootstrap).
    token_required: bool = False


class AdminUserOut(BaseModel):
    id: int
    username: str
    created_at: datetime

    model_config = {"from_attributes": True}


class UserOut(BaseModel):
    """Public representation of an OIDC user (for admin dropdowns)."""

    id: int
    username: str
    display_name: str | None = None
    email: str | None = None
    enabled: bool
    created_at: datetime
    workspace_count: int = 0

    model_config = {"from_attributes": True}


class SessionUserOut(BaseModel):
    """Unified response from /api/me for both admin and OIDC users."""

    id: int
    username: str
    role: Literal["admin", "user"]
    display_name: str | None = None
    email: str | None = None
    created_at: datetime
    workspaces: list[UserWorkspaceMembership] = []

    model_config = {"from_attributes": True}


class UserWorkspaceMembership(BaseModel):
    """A user's membership in a workspace (for /api/me and admin detail)."""

    workspace_id: int
    workspace_name: str
    workspace_slug: str
    role: str

    model_config = {"from_attributes": True}


class UserUpdateIn(BaseModel):
    """Admin-editable fields on an OIDC user."""

    enabled: bool | None = None
    display_name: str | None = None
    email: str | None = None


class UserDetailOut(BaseModel):
    """Admin detail view of a user, including workspace memberships."""

    id: int
    username: str
    oidc_subject: str
    display_name: str | None = None
    email: str | None = None
    enabled: bool
    created_at: datetime
    updated_at: datetime
    workspaces: list[UserWorkspaceMembership] = []

    model_config = {"from_attributes": True}
