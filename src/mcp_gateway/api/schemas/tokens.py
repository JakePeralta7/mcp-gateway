"""Pydantic schemas for API-token management (EAB-78, hub ADR 0022)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.auth.api_tokens import (
    MAX_EXPIRY_DAYS,
    display_prefix,
    normalize_scopes,
    utcnow,
)
from mcp_gateway.auth.key_reminders import rotation_reminder
from mcp_gateway.db.models import ApiToken


class ApiTokenCreateIn(BaseModel):
    """Create request: name, optional scopes (default read), optional expiry."""

    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] | None = None
    # Omitted means the 90-day default; there is no never-expires option.
    expires_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def name_valid(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be empty")
        return cleaned

    @field_validator("scopes")
    @classmethod
    def scopes_valid(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        try:
            return normalize_scopes(value)
        except ValueError as error:
            raise ValueError(str(error)) from None

    @field_validator("expires_at")
    @classmethod
    def expires_at_valid(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must include a timezone offset")
        now = utcnow()
        if value <= now:
            raise ValueError("expires_at must be in the future")
        if value > now + timedelta(days=MAX_EXPIRY_DAYS):
            raise ValueError(f"expires_at must be at most {MAX_EXPIRY_DAYS} days ahead")
        return value


class ApiTokenOut(BaseModel):
    """Token metadata; the plaintext never appears on reads."""

    id: int
    name: str
    prefix: str
    owner_type: Literal["admin", "user"]
    scopes: list[str]
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    revoked_at: datetime | None
    # Rotation reminders are computed on read and never affect validity.
    age_days: int = 0
    days_until_expiry: int | None = None
    rotation_due: bool = False
    rotation_reasons: list[str] = Field(default_factory=list)


class ApiTokenCreatedOut(ApiTokenOut):
    """Creation/rotation response: ``token`` is returned exactly once."""

    token: str


def api_token_out(row: ApiToken) -> ApiTokenOut:
    """Project a row (no plaintext) with its rotation reminder."""
    reminder = rotation_reminder(row.created_at, row.expires_at, utcnow())
    return ApiTokenOut(
        id=row.id,
        name=row.name,
        prefix=row.token_prefix,
        owner_type="admin" if row.admin_user_id is not None else "user",
        scopes=list(row.scopes or ()),
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        age_days=reminder.age_days,
        days_until_expiry=reminder.days_until_expiry,
        rotation_due=reminder.rotation_due,
        rotation_reasons=list(reminder.reasons),
    )


def api_token_created_out(row: ApiToken, plaintext: str) -> ApiTokenCreatedOut:
    """The one-time creation response: metadata plus the plaintext token."""
    return ApiTokenCreatedOut(**api_token_out(row).model_dump(), token=plaintext)


def token_prefix(plaintext: str) -> str:
    """Display prefix helper re-exported for the API module."""
    return display_prefix(plaintext)
