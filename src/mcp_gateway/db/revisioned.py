"""Registry and shared primitives for DB-backed revisioned snapshots.

Config, the MCP catalog and the skill catalog all keep an in-memory snapshot of
Postgres state, guarded by a singleton revision row and converged across
replicas with ``NOTIFY`` plus polling. This module owns only those shared facts:

* the singleton id and revision SQL, derived from the ORM state model;
* the NOTIFY channel and listener label for each resource;
* row-locked read/bump helpers used by each store.

Validation, CRUD and snapshot construction stay in the owning store.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.channels import CATALOG_CHANNEL, CONFIG_CHANNEL, SKILL_CATALOG_CHANNEL
from mcp_gateway.db.models import Base, CatalogState, ConfigState, SkillCatalogState

STATE_ID = 1


@dataclass(frozen=True)
class RevisionedResourceSpec:
    """Identity and revision facts for one DB-authoritative snapshot."""

    name: str
    state_model: type[Base]
    channel: str
    label: str
    state_id: int = STATE_ID

    @property
    def revision_sql(self) -> str:
        """Revision query used by the LISTEN fallback poller."""
        return (
            f"SELECT revision FROM {self.state_model.__tablename__} "
            f"WHERE id = {self.state_id}"
        )


REVISIONED_RESOURCES: dict[str, RevisionedResourceSpec] = {
    spec.name: spec
    for spec in (
        RevisionedResourceSpec("config", ConfigState, CONFIG_CHANNEL, "config"),
        RevisionedResourceSpec("catalog", CatalogState, CATALOG_CHANNEL, "catalog"),
        RevisionedResourceSpec(
            "skill_catalog", SkillCatalogState, SKILL_CATALOG_CHANNEL, "skill-catalog"
        ),
    )
}

CONFIG_RESOURCE = REVISIONED_RESOURCES["config"]
CATALOG_RESOURCE = REVISIONED_RESOURCES["catalog"]
SKILL_CATALOG_RESOURCE = REVISIONED_RESOURCES["skill_catalog"]


async def lock_revision(
    db: AsyncSession,
    spec: RevisionedResourceSpec,
    expected_revision: int | None,
    *,
    missing_error: Callable[[], Exception],
    conflict_error: Callable[[int, int], Exception] | None = None,
) -> int:
    """Lock the singleton row and optionally check the caller's revision."""
    state_model: Any = spec.state_model
    state = (
        await db.execute(
            select(state_model)
            .where(state_model.id == spec.state_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if state is None:
        raise missing_error()
    current = int(state.revision)
    if conflict_error is not None and expected_revision != current:
        if expected_revision is None:
            raise RuntimeError("expected_revision is required when a conflict error is configured")
        raise conflict_error(expected_revision, current)
    return current


async def bump_revision(
    db: AsyncSession, spec: RevisionedResourceSpec, current: int
) -> int:
    """Advance the singleton revision and emit its NOTIFY payload."""
    state: Any = await db.get(spec.state_model, spec.state_id)
    if state is None:
        raise RuntimeError("revision state row is missing")
    state.revision = current + 1
    await db.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": spec.channel, "payload": str(current + 1)},
    )
    return current + 1
