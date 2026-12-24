"""Tiny in-process TTL cache used for cached tool responses."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any


class TTLCache:
    """Asyncio-safe cache with per-entry TTL and a bounded entry count.

    Entries are evicted lazily on access (expired) and eagerly when the size
    limit is hit (oldest inserted first). All mutations run under a single
    asyncio lock, so callers may use it from any coroutine.

    Entries are scoped by ``scope`` (e.g. a workspace id) so callers
    can size or clear only the entries belonging to one scope.
    The scope is part of the cache key to ensure isolation.
    """

    def __init__(self, max_entries: int = 10_000, default_ttl_seconds: float = 30.0) -> None:
        self.max_entries = max(1, max_entries)
        self.default_ttl_seconds = max(0.0, default_ttl_seconds)
        self._data: dict[tuple[Any, Any], tuple[float, Any]] = {}
        # Cumulative hits/misses per scope, used by the admin/user cache views.
        self._stats: dict[Any, tuple[int, int]] = {}
        self._lock = asyncio.Lock()

    def _make_key(self, key: Any, scope: Any = None) -> tuple[Any, Any]:
        return (key, scope)

    def _record_miss(self, scope: Any) -> None:
        hits, misses = self._stats.get(scope, (0, 0))
        self._stats[scope] = (hits, misses + 1)

    async def get(self, key: Any, scope: Any = None) -> Any:
        """Return a copy of the cached value, or None if absent/expired.

        A deep copy is handed out so callers cannot mutate the stored object
        (e.g. a cached ``CallToolResult``) and poison later cache hits.
        Expired entries are dropped.
        """
        full_key = self._make_key(key, scope)
        async with self._lock:
            entry = self._data.get(full_key)
            if entry is None:
                self._record_miss(scope)
                return None
            expires_at, value = entry
            if expires_at < time.monotonic():
                del self._data[full_key]
                self._record_miss(scope)
                return None
            hits, misses = self._stats.get(scope, (0, 0))
            self._stats[scope] = (hits + 1, misses)
            return copy.deepcopy(value)

    async def set(
        self, key: Any, value: Any, ttl_seconds: float | None = None, scope: Any = None
    ) -> None:
        ttl = self.default_ttl_seconds if ttl_seconds is None else max(0.0, ttl_seconds)
        if ttl <= 0:
            return
        expires_at = time.monotonic() + ttl
        full_key = self._make_key(key, scope)
        async with self._lock:
            self._data[full_key] = (expires_at, value)
            if len(self._data) > self.max_entries:
                oldest = next(iter(self._data))
                del self._data[oldest]

    async def clear(self, scope: Any = None) -> int:
        """Drop all entries (or just ``scope``) and return how many were removed."""
        async with self._lock:
            if scope is None:
                count = len(self._data)
                self._data.clear()
                return count
            keys = [k for k in self._data.keys() if k[1] == scope]
            for key in keys:
                del self._data[key]
            return len(keys)

    def size(self, scope: Any = None) -> int:
        """Current entry count, optionally restricted to one ``scope`` (for tests/admin UI)."""
        if scope is None:
            return len(self._data)
        return sum(1 for k in self._data.keys() if k[1] == scope)

    def stats(self, scope: Any = None) -> dict[str, int]:
        """Cumulative hit/miss counts for one scope (or all scopes when ``scope`` is None)."""
        if scope is not None:
            hits, misses = self._stats.get(scope, (0, 0))
            return {"hits": hits, "misses": misses}
        totals = self._stats.values()
        return {
            "hits": sum(hits for hits, _ in totals),
            "misses": sum(misses for _, misses in totals),
        }
