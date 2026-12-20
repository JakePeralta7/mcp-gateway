"""Skill catalog and source read tools.

Skill catalog/source mutations (including source credentials and sync/apply)
are not in the public token contract, so they are not exposed.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import EntryId, Limit, Page, SourceId


@read_tool("admin_list_skill_catalogs")
@runtime.gateway_errors
def admin_list_skill_catalogs() -> dict[str, Any]:
    """List skill catalogs and their entries (one composite payload)."""
    return _shared.one("getAdminSkills")


@read_tool("admin_list_skill_sources")
@runtime.gateway_errors
def admin_list_skill_sources(page: Page = 1, limit: Limit = 50) -> ListResult:
    """List skill sources (credentials stay masked by the API)."""
    return _shared.paged("getAdminSkillsSources", page=page, limit=limit)


@read_tool("admin_get_skill_source")
@runtime.gateway_errors
def admin_get_skill_source(source_id: SourceId) -> dict[str, Any]:
    """Get one skill source (credential hint only, never the secret)."""
    return _shared.one("getAdminSkillsSourcesBySourceId", path_params={"source_id": source_id})


@read_tool("admin_list_skill_source_revisions")
@runtime.gateway_errors
def admin_list_skill_source_revisions(
    source_id: SourceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List the revisions of a skill source."""
    return _shared.paged(
        "getAdminSkillsSourcesBySourceIdRevisions",
        path_params={"source_id": source_id},
        page=page,
        limit=limit,
    )


@read_tool("admin_get_skill_entry")
@runtime.gateway_errors
def admin_get_skill_entry(entry_id: EntryId) -> dict[str, Any]:
    """Get one skill catalog entry by id."""
    return _shared.one("getAdminSkillsByEntryId", path_params={"entry_id": entry_id})
