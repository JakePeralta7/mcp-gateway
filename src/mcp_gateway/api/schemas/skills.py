"""Admin API schemas for hosted HTTP skill catalogs."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from mcp_gateway.skills.catalog import SKILL_FILE
from mcp_gateway.skills.catalog_store import HostedCatalog, HostedSkill, skill_catalog_store


class SkillFileIn(BaseModel):
    """Writable file content; GET-only digest/size metadata is ignored on PUT."""

    model_config = ConfigDict(extra="forbid")

    path: str
    content: str
    digest: str | None = Field(default=None, exclude=True)
    size: int | None = Field(default=None, exclude=True)


class SkillCatalogEntryIn(BaseModel):
    """Writable skill fields.

    GET-only metadata is accepted so a GET response can be sent back verbatim by
    a PUT, but it is excluded from writes. ``catalog_url_masked`` is also
    excluded so a revealed URL from a mutation response cannot overwrite the
    opaque token during an update.
    """

    model_config = ConfigDict(extra="forbid")

    workspace_id: int
    is_global: bool = False
    name: str
    description: str
    manifest: str
    files: list[SkillFileIn] = Field(default_factory=list)
    enabled: bool = True

    id: int | None = Field(default=None, exclude=True)
    token_hint: str | None = Field(default=None, exclude=True)
    version: str | None = Field(default=None, exclude=True)
    revision: int | None = Field(default=None, exclude=True)
    updated_at: str | None = Field(default=None, exclude=True)
    updated_by: str | None = Field(default=None, exclude=True)
    catalog_url_masked: str | None = Field(default=None, exclude=True)


class SkillFileOut(BaseModel):
    path: str
    content: str
    digest: str
    size: int


class SkillCatalogEntryOut(BaseModel):
    id: int
    workspace_id: int
    is_global: bool
    name: str
    description: str
    manifest: str
    files: list[SkillFileOut]
    enabled: bool
    token_hint: str
    version: str
    revision: int
    updated_at: str | None = None
    updated_by: str | None = None
    catalog_url_masked: str


class SkillCatalogOut(BaseModel):
    """A token-protected catalog scope shared by one or more skills."""

    workspace_id: int | None = None
    entry_id: int
    token_hint: str
    catalog_url_masked: str
    skill_count: int
    enabled_skill_count: int


class SkillCatalogListOut(BaseModel):
    revision: int
    entries: list[SkillCatalogEntryOut]
    catalogs: list[SkillCatalogOut] = Field(default_factory=list)


class SkillCatalogMutationOut(BaseModel):
    id: int
    name: str
    version: str
    revision: int
    workspace_id: int
    is_global: bool
    catalog_token: str | None = None
    catalog_url: str | None = None


class SkillCatalogReloadOut(BaseModel):
    revision: int


def masked_catalog_url(public_base_url: str, token: str) -> str:
    """Build a URL safe to display in a list view."""
    hint = token_hint(token)
    return f"{public_base_url.rstrip('/')}/.well-known/skills/{'*' * 12}{hint}/"


def token_hint(token: str) -> str:
    return token[-4:] if len(token) >= 4 else "****"


async def skill_catalog_entry_out(
    entry: HostedSkill, *, public_base_url: str
) -> SkillCatalogEntryOut:
    files: list[SkillFileOut] = []
    for file in entry.files:
        # SKILL.md is exposed as ``manifest``; keeping it out of ``files`` lets a
        # GET response be sent back verbatim to PUT without duplicating it.
        if file.path == SKILL_FILE:
            continue
        content = await skill_catalog_store.read_file(entry.id, file.path)
        files.append(
            SkillFileOut(
                path=file.path,
                content=content or "",
                digest=file.digest,
                size=file.size,
            )
        )
    return SkillCatalogEntryOut(
        id=entry.id,
        workspace_id=entry.workspace_id,
        is_global=entry.is_global,
        name=entry.name,
        description=entry.description,
        manifest=entry.manifest,
        files=files,
        enabled=entry.enabled,
        token_hint=token_hint(entry.catalog_token),
        version=entry.version,
        revision=entry.revision,
        updated_at=entry.updated_at,
        updated_by=entry.updated_by,
        catalog_url_masked=masked_catalog_url(public_base_url, entry.catalog_token),
    )


def catalog_url(public_base_url: str, token: str) -> str:
    return f"{public_base_url.rstrip('/')}/.well-known/skills/{token}/"


def skill_catalog_out(catalog: HostedCatalog, *, public_base_url: str) -> SkillCatalogOut:
    return SkillCatalogOut(
        workspace_id=catalog.workspace_id,
        entry_id=catalog.entry_id,
        token_hint=token_hint(catalog.token),
        catalog_url_masked=masked_catalog_url(public_base_url, catalog.token),
        skill_count=catalog.skill_count,
        enabled_skill_count=catalog.enabled_skill_count,
    )
