"""``skills`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["SkillsResource"]


class SkillsResource:
    """Typed wrappers for the read-only ``skills.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminSkills",
        "getAdminSkillsByEntryId",
        "getAdminSkillsSources",
        "getAdminSkillsSourcesBySourceId",
        "getAdminSkillsSourcesBySourceIdRevisions",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list_entries(self) -> OperationResult:
        """Skill catalog entries and catalogs (``getAdminSkills``)."""
        return self._execute("getAdminSkills")

    def get_entry(self, entry_id: int) -> OperationResult:
        """One skill catalog entry (``getAdminSkillsByEntryId``)."""
        return self._execute("getAdminSkillsByEntryId", path_params={"entry_id": entry_id})

    def list_sources(self) -> OperationResult:
        """Every skill source (``getAdminSkillsSources``)."""
        return self._execute("getAdminSkillsSources")

    def get_source(self, source_id: int) -> OperationResult:
        """One skill source (``getAdminSkillsSourcesBySourceId``)."""
        return self._execute(
            "getAdminSkillsSourcesBySourceId", path_params={"source_id": source_id}
        )

    def list_source_revisions(self, source_id: int) -> OperationResult:
        """Sync revisions of a source (``getAdminSkillsSourcesBySourceIdRevisions``)."""
        return self._execute(
            "getAdminSkillsSourcesBySourceIdRevisions",
            path_params={"source_id": source_id},
        )
