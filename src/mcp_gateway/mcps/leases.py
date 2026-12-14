"""Atomic Postgres leases for downstream MCP runtime ownership.

A lease is renewed on every manager tick (5s) and expires after 30s, so a
crashed replica stops owning an MCP without manual intervention. Acquisition
is a single conditional UPSERT: either this replica already owns the row, the
previous owner let it expire, or no row exists. There is no check-then-write
race between replicas.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select, text

from mcp_gateway.db.models import Mcp, McpRuntimeLease, Workspace
from mcp_gateway.mcps.handle import mcp_slug

LEASE_TTL_SECONDS = 30

_ACQUIRE_SQL = text("""
    INSERT INTO mcp_runtime_leases (mcp_id, owner_id, expires_at, updated_at)
    VALUES (:mcp_id, :owner_id, now() + make_interval(secs => :ttl), now())
    ON CONFLICT (mcp_id) DO UPDATE
       SET owner_id = EXCLUDED.owner_id,
           expires_at = EXCLUDED.expires_at,
           updated_at = now()
     WHERE mcp_runtime_leases.owner_id = EXCLUDED.owner_id
        OR mcp_runtime_leases.expires_at <= now()
    RETURNING owner_id
""")


async def try_acquire(
    factory: Any,
    mcp_id: int,
    owner_id: str,
    *,
    ttl_seconds: int = LEASE_TTL_SECONDS,
) -> bool:
    """Renew or take the lease for ``mcp_id``; return False if another owner holds it."""
    async with factory() as db:
        result = await db.execute(
            _ACQUIRE_SQL,
            {"mcp_id": mcp_id, "owner_id": owner_id, "ttl": ttl_seconds},
        )
        acquired = result.scalar_one_or_none() is not None
        await db.commit()
    return acquired


async def acquire_many(
    factory: Any,
    mcp_ids: Iterable[int],
    owner_id: str,
    *,
    ttl_seconds: int = LEASE_TTL_SECONDS,
) -> set[int]:
    """Renew/take the leases for ``mcp_ids`` in one UPSERT statement.

    Same conditional semantics as :func:`try_acquire` per id (own row, expired
    row, or no row → this replica owns it; a live row owned by another replica
    is untouched), but a single ``INSERT ... VALUES (...)`` per manager tick
    instead of one round-trip per MCP. Ids whose target row is held by another
    replica simply do not appear in the result. Callers must pass only ids
    that exist in ``mcps``: one FK violation would abort the whole batch (the
    manager tick filters out handles for deleted rows before calling).
    """
    ids = sorted({int(mid) for mid in mcp_ids})
    if not ids:
        return set()
    placeholders = ", ".join(f"(CAST(:id_{index} AS int))" for index in range(len(ids)))
    sql = text(f"""
        INSERT INTO mcp_runtime_leases (mcp_id, owner_id, expires_at, updated_at)
        SELECT v.mcp_id, :owner_id, now() + make_interval(secs => :ttl), now()
          FROM (VALUES {placeholders}) AS v(mcp_id)
        ON CONFLICT (mcp_id) DO UPDATE
           SET owner_id = EXCLUDED.owner_id,
               expires_at = EXCLUDED.expires_at,
               updated_at = now()
         WHERE mcp_runtime_leases.owner_id = EXCLUDED.owner_id
            OR mcp_runtime_leases.expires_at <= now()
        RETURNING mcp_id
    """)
    params: dict[str, Any] = {f"id_{index}": mid for index, mid in enumerate(ids)}
    params.update({"owner_id": owner_id, "ttl": ttl_seconds})
    async with factory() as db:
        rows = (await db.execute(sql, params)).scalars().all()
        await db.commit()
    return {int(row) for row in rows}


async def release(factory: Any, mcp_id: int, owner_id: str) -> None:
    """Release a lease only if this replica still owns it."""
    async with factory() as db:
        await db.execute(
            text("DELETE FROM mcp_runtime_leases WHERE mcp_id = :mcp_id AND owner_id = :owner_id"),
            {"mcp_id": mcp_id, "owner_id": owner_id},
        )
        await db.commit()


async def release_all(factory: Any, owner_id: str) -> None:
    """Release every lease held by this replica (used on graceful shutdown)."""
    async with factory() as db:
        await db.execute(
            text("DELETE FROM mcp_runtime_leases WHERE owner_id = :owner_id"),
            {"owner_id": owner_id},
        )
        await db.commit()


async def owned_now(factory: Any, mcp_ids: list[int], owner_id: str) -> set[int]:
    """Return the subset of ``mcp_ids`` whose unexpired lease this replica holds."""
    if not mcp_ids:
        return set()
    async with factory() as db:
        rows = (
            (
                await db.execute(
                    select(McpRuntimeLease.mcp_id).where(
                        McpRuntimeLease.mcp_id.in_(mcp_ids),
                        McpRuntimeLease.owner_id == owner_id,
                        McpRuntimeLease.expires_at > func.now(),
                    )
                )
            )
            .scalars()
            .all()
        )
    return set(rows)


async def active_mcp_ids(factory: Any) -> set[int]:
    """Return every MCP id with an unexpired runtime lease."""
    async with factory() as db:
        rows = (
            (
                await db.execute(
                    select(McpRuntimeLease.mcp_id).where(McpRuntimeLease.expires_at > func.now())
                )
            )
            .scalars()
            .all()
        )
    return set(rows)


async def mcp_id_for_namespace(
    factory: Any,
    ws_slug: str,
    mcp_slug_: str,
    *,
    workspace_id: int | None = None,
) -> int | None:
    """Resolve a ``{ws_slug}__{mcp_slug}`` prefix to an MCP id from the DB.

    A replica that does not own an MCP has no local handle for it, so routing
    must not depend on process-local state. Workspace slugs are immutable and
    MCP slugs follow :func:`mcp_gateway.mcps.handle.mcp_slug`, matching the
    names clients see in ``tools/list``.
    """
    async with factory() as db:
        stmt = select(Mcp.id, Mcp.name).join(Workspace, Workspace.id == Mcp.workspace_id)
        if workspace_id is not None:
            stmt = stmt.where(Mcp.workspace_id == workspace_id)
        rows = (await db.execute(stmt.where(Workspace.slug == ws_slug))).all()
    for mcp_id, name in rows:
        if mcp_slug(name) == mcp_slug_:
            return mcp_id
    return None


async def owner_hints(factory: Any, workspace_id: int) -> dict[int, str]:
    """Return active owners for enabled MCPs in a workspace, keyed by MCP id."""
    async with factory() as db:
        rows = (
            await db.execute(
                select(McpRuntimeLease.mcp_id, McpRuntimeLease.owner_id)
                .join(Mcp, Mcp.id == McpRuntimeLease.mcp_id)
                .where(
                    Mcp.workspace_id == workspace_id,
                    Mcp.enabled.is_(True),
                    McpRuntimeLease.expires_at > func.now(),
                )
            )
        ).all()
    return {row[0]: row[1] for row in rows}


async def non_owner_hint(
    factory: Any, workspace_id: int, owner_id: str, *, mcp_id: int | None = None
) -> str | None:
    """Return a competing owner id when this replica cannot serve a request.

    With ``mcp_id`` the check is per MCP: a replica may own one MCP in a
    workspace but not another. Without it, the legacy workspace-level check is
    used (``None`` when this replica owns at least one MCP in the workspace).
    ``None`` also means no active lease exists yet.
    """
    hints = await owner_hints(factory, workspace_id)
    if mcp_id is not None:
        owner = hints.get(mcp_id)
        if owner is None or owner == owner_id:
            return None
        return owner
    owners = set(hints.values())
    if not owners or owner_id in owners:
        return None
    return sorted(owners)[0]
