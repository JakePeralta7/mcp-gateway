"""Shared Postgres-backed fixed-window rate limiting.

Auth endpoints and the per-agent tool-call quota count against
``rate_limit_counters`` instead of per-process memory, so every replica
enforces the same budget and counters survive restarts (no external service
such as Redis is required). Each hit is one atomic ``INSERT ... ON CONFLICT
DO UPDATE count = count + 1 RETURNING count`` against the aligned window, so
concurrent replicas cannot lose increments.

Windows are aligned to the epoch (``window_start = floor(now / window) *
window``), which means a burst straddling a boundary can use up to twice the
budget across the two windows — the accepted fixed-window tradeoff. Expired
rows for the same scope are deleted opportunistically on each hit (bounded
to a small batch, newest windows kept), so no background sweeper is needed;
scopes that go quiet simply stop accumulating rows, and their last expired
rows are reclaimed whenever the scope is next hit.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.models import RateLimitCounter

#: Scope for the per-agent tool-call quota; the counter key is str(agent.id).
AGENT_TOOL_CALLS_SCOPE = "agent_tool_calls"

#: Window length (seconds) for the per-agent tool-call quota.
AGENT_TOOL_CALLS_WINDOW_SECONDS = 60

_CLEANUP_BATCH = 500


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of recording one hit against a fixed-window budget."""

    allowed: bool
    count: int
    limit: int
    retry_after_seconds: int


async def increment_fixed_window(
    db_factory: async_sessionmaker[AsyncSession],
    *,
    scope: str,
    key: str,
    limit: int,
    window_seconds: int,
    now_epoch: float | None = None,
) -> RateLimitDecision:
    """Atomically record one hit and report whether it is within ``limit``.

    ``db_factory`` is an async-session factory (``async with db_factory() as
    db``). The increment and the opportunistic expiry cleanup commit together
    in a short-lived session, independent of any caller transaction.
    """
    current = int(time.time() if now_epoch is None else now_epoch)
    window_start = (current // window_seconds) * window_seconds
    expires_at = datetime.fromtimestamp(window_start + window_seconds, tz=UTC)
    async with db_factory() as db:
        stmt = (
            pg_insert(RateLimitCounter)
            .values(
                scope=scope,
                key=key,
                window_start=window_start,
                count=1,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=["scope", "key", "window_start"],
                set_={
                    "count": RateLimitCounter.count + 1,
                    "expires_at": expires_at,
                },
            )
            .returning(RateLimitCounter.count)
        )
        count = int((await db.execute(stmt)).scalar_one())
        # Opportunistic cleanup: reclaim this scope's expired windows, bounded
        # so a long-quiet scope cannot turn one hit into a huge delete.
        await db.execute(
            text(
                "DELETE FROM rate_limit_counters WHERE ctid IN ("
                "SELECT ctid FROM rate_limit_counters "
                "WHERE scope = :scope AND expires_at < :now LIMIT :batch)"
            ),
            {
                "scope": scope,
                "now": datetime.fromtimestamp(current, tz=UTC),
                "batch": _CLEANUP_BATCH,
            },
        )
        await db.commit()
    allowed = count <= limit
    retry_after = 0 if allowed else max(1, window_start + window_seconds - current)
    return RateLimitDecision(
        allowed=allowed, count=count, limit=limit, retry_after_seconds=retry_after
    )
