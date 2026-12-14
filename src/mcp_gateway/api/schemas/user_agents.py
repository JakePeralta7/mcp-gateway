"""Pydantic schemas for user-managed (OIDC) agents."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class UserAgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    workspace_id: int
    policy_ids: list[int] | None = None
    enabled: bool = True
    auth_type: Literal["api_key", "oidc"] = "api_key"
    tool_exposure_mode: Literal["full", "search"] | None = None
