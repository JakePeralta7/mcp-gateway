"""Pydantic schemas for the HITL tool-approval callback API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ApproveRequest(BaseModel):
    approved_by: str = Field(min_length=1, max_length=120)


class RejectRequest(BaseModel):
    rejection_reason: str = Field(min_length=1, max_length=500)
    rejected_by: str = Field(min_length=1, max_length=120)
