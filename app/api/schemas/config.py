"""Pydantic schemas for the database-backed configuration API."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ConfigVisibility(BaseModel):
    """Declarative condition for showing a wizard field."""

    key: str
    equals: str


class ConfigEntryOut(BaseModel):
    key: str
    value: Any | None
    effective_value: Any | None = None
    type: str
    section: str
    section_label: str
    description: str
    label: str
    order: int
    wizard_group: str | None = None
    visible_when: ConfigVisibility | None = None
    # Settings-page grouping metadata; advanced groups render collapsed.
    ui_group: str | None = None
    ui_group_label: str | None = None
    ui_group_order: int = 0
    advanced: bool = False
    # Registry seed default for non-secret keys; omitted for write-only secrets.
    default: Any | None = None
    secret: bool
    restart_required: bool
    optional: bool = False
    ui_hidden: bool = False
    pending_restart: bool = False
    choices: list[str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    exclusive_minimum: bool = False
    revision: int
    updated_at: str | None = None
    updated_by: str | None = None
    configured: bool = True
    hint: str | None = None


class ConfigListOut(BaseModel):
    revision: int
    sections: list[str]
    section_labels: dict[str, str]
    wizard_groups: list[str]
    entries: list[ConfigEntryOut]


class ConfigUpdateIn(BaseModel):
    """One atomic save: non-secret values plus draft secret set/clear changes.

    ``secrets`` keeps the write-only secret lifecycle in the same form draft as
    ordinary fields: a string sets/replaces the value and ``null`` clears it.
    Omitting a key keeps the stored secret untouched.
    """

    changes: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str | None] = Field(default_factory=dict)
    expected_revision: int


class ConfigUpdateOut(BaseModel):
    revision: int
    applied: list[str]
    applied_now: list[str]
    restart_required: list[str]


class SecretUpdateIn(BaseModel):
    value: str
    expected_revision: int


class ReloadOut(BaseModel):
    revision: int
