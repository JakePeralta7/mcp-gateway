"""Pydantic schemas for the trusted-CA administration API."""

from __future__ import annotations

from pydantic import BaseModel


class TrustedCAIn(BaseModel):
    name: str
    content: str


class TrustedCAOut(BaseModel):
    id: int
    name: str
    fingerprint: str
    created_at: str


class TrustedCADetailOut(TrustedCAOut):
    content: str
