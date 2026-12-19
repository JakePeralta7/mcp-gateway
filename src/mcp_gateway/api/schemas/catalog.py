"""Admin API schemas for database-backed MCP catalog entries."""

from __future__ import annotations

import re
from typing import Any, Literal, overload

from pydantic import BaseModel, Field, field_validator

from mcp_gateway.api.schemas.mcps import EnvVarOut, McpCatalogEntryOut
from mcp_gateway.mcps.catalog import CatalogEntryModel, McpCatalogEntry

_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,99}$")


class CatalogEntryIn(CatalogEntryModel):
    """Same validation as a shipped YAML entry, plus an API key format check.

    The read-only admin metadata is accepted so a GET response can be sent back
    verbatim by a PUT, but it is excluded from writes. Unknown fields are still
    rejected by the inherited ``extra="forbid"`` config.
    """

    source: str | None = Field(default=None, exclude=True)
    seed_hash: str | None = Field(default=None, exclude=True)
    drifted: bool | None = Field(default=None, exclude=True)
    revision: int | None = Field(default=None, exclude=True)
    updated_at: str | None = Field(default=None, exclude=True)
    updated_by: str | None = Field(default=None, exclude=True)

    @field_validator("key")
    @classmethod
    def key_format(cls, value: str) -> str:
        if not _KEY_PATTERN.fullmatch(value):
            raise ValueError(
                "key must be 2-100 lowercase letters, digits, hyphens or underscores, "
                "starting with a letter or digit"
            )
        return value


# The DB-backed admin catalog response: the field set comes from
# ``McpCatalogEntryOut``, the runtime catalog response. The eight shared fields
# below are re-declared without defaults on purpose: the base declares defaults
# for them, and re-declaring restores the requiredness of the existing wire
# contract. Field order is inherited and is part of the emitted ``required``
# order. No docstring, so the model keeps the base's (absent) OpenAPI description.
class CatalogEntryOut(McpCatalogEntryOut):
    command: list[str]
    env: list[EnvVarOut]
    persistent: bool
    tool_annotations: dict[str, dict[str, bool]]
    transport: str
    path: str
    publish: bool
    headers: dict[str, str]
    source: str
    seed_hash: str | None = None
    drifted: bool = False
    revision: int
    updated_at: str | None = None
    updated_by: str | None = None


class CatalogListOut(BaseModel):
    revision: int
    entries: list[CatalogEntryOut]


class CatalogMutationOut(BaseModel):
    revision: int
    key: str


class CatalogReloadOut(BaseModel):
    revision: int


class CatalogRevisionOut(BaseModel):
    id: int
    content_hash: str
    source: str
    state: str
    created_at: str | None = None
    promoted_at: str | None = None
    # T25b HITL re-check: pending until the post-promotion comparison
    # settles, then complete or unavailable (reason inside the report).
    hitl_recheck_status: str = "pending"
    hitl_recheck_at: str | None = None
    hitl_recheck_report: dict[str, Any] = Field(default_factory=dict)


class CatalogRevisionListOut(BaseModel):
    revisions: list[CatalogRevisionOut]
    promoted_revision_id: int | None = None
    previous_promoted_revision_id: int | None = None


class CatalogPreflightOut(BaseModel):
    ok: bool
    errors: list[str]
    diff: dict[str, Any]
    hitl_impact: list[dict[str, Any]]


class CatalogRevisionDetailOut(CatalogRevisionOut):
    snapshot: list[dict[str, Any]]
    preflight: CatalogPreflightOut
    # T25b: diff recomputed against the CURRENT promoted pointer on read
    # (fresh; the stage-time record stays inside ``preflight.diff``).
    diff: dict[str, Any] = Field(default_factory=dict)
    current_promoted_revision_id: int | None = None


class CatalogPromoteOut(BaseModel):
    revision_id: int
    content_hash: str
    state: str
    promoted_revision_id: int
    previous_promoted_revision_id: int | None = None
    revision: int
    # Recheck outcome when it settled synchronously, else pending.
    hitl_recheck_status: str = "pending"
    hitl_recheck_at: str | None = None
    hitl_recheck_report: dict[str, Any] = Field(default_factory=dict)


@overload
def catalog_entry_out(
    entry: McpCatalogEntry,
    *,
    strip_headers: bool = False,
    with_metadata: Literal[False] = False,
    drifted: bool = False,
) -> McpCatalogEntryOut: ...
@overload
def catalog_entry_out(
    entry: McpCatalogEntry,
    *,
    strip_headers: bool = False,
    with_metadata: Literal[True],
    drifted: bool = False,
) -> CatalogEntryOut: ...
def catalog_entry_out(
    entry: McpCatalogEntry,
    *,
    strip_headers: bool = False,
    with_metadata: bool = False,
    drifted: bool = False,
) -> McpCatalogEntryOut:
    """Serialize a catalog entry for the MCP catalog views.

    One implementation for both surfaces: the default returns the
    ``McpCatalogEntryOut`` runtime contract (the admin mcps catalog view and
    the member workspace catalog), while ``with_metadata=True`` returns the
    DB-backed admin catalog editor's ``CatalogEntryOut`` with its
    catalog-store metadata.

    ``strip_headers`` is for member-facing views (the workspace catalog
    route in ``user_resources.py``): a header value may be a literal
    credential rather than an ``${ENV}`` template, so members must never
    be echoed header values - the same strip-all pattern as the member
    ``redact_all`` view in ``_redact``. The default keeps admin views
    unchanged.
    """
    shared: dict[str, Any] = dict(
        key=entry.key,
        name=entry.name,
        description=entry.description,
        image=entry.image,
        command=list(entry.command),
        env=[
            EnvVarOut(
                name=v.name,
                description=v.description,
                required=v.required,
                default=v.default,
                secret=v.secret,
            )
            for v in entry.env
        ],
        persistent=entry.persistent,
        data_path=entry.data_path,
        tool_annotations=dict(entry.tool_annotations),
        transport=entry.transport,
        container_port=entry.container_port,
        path=entry.path,
        publish=entry.publish,
        network=entry.network,
        disable_network=entry.disable_network,
        headers={} if strip_headers else dict(entry.headers),
        high_privilege=entry.high_privilege,
    )
    if with_metadata:
        return CatalogEntryOut(
            **shared,
            source=entry.source,
            seed_hash=entry.seed_hash,
            drifted=drifted,
            revision=entry.revision,
            updated_at=entry.updated_at,
            updated_by=entry.updated_by,
        )
    return McpCatalogEntryOut(**shared)
