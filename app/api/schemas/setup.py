"""Pydantic schemas for the first-run setup wizard API."""

from __future__ import annotations

from pydantic import BaseModel


class SetupStatusOut(BaseModel):
    needs_admin: bool
    setup_completed: bool


class CompleteSetupIn(BaseModel):
    expected_revision: int


class CompleteSetupOut(BaseModel):
    revision: int
