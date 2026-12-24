"""Pydantic schemas for the legacy runtime-settings compatibility API."""

from __future__ import annotations

from pydantic import BaseModel


class SettingOut(BaseModel):
    key: str
    value: str
    created_at: str
    updated_at: str


class SettingIn(BaseModel):
    value: str
