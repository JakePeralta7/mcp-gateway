"""LoopBoundLock: identity per loop, cross-loop safety and serialization.

The helper replaces three copies of "recreate the asyncio lock when the running
loop changes" bookkeeping in the revisioned stores. asyncio locks are bound to
the loop that first uses them, so a lock left behind by a closed loop (tests,
``asyncio.run`` preloads) must never be reused.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db.revisioned import LoopBoundLock
from app.db.revisioned_store import RevisionedSnapshotStore
from app.mcps.catalog_store import CatalogStore
from app.skills.catalog_store import SkillCatalogStore

_SRC = Path(__file__).resolve().parents[2] / "app"


async def test_same_loop_returns_same_lock() -> None:
    bound = LoopBoundLock()
    assert bound.for_current_loop() is bound.for_current_loop()


def test_new_loop_returns_new_lock() -> None:
    bound = LoopBoundLock()
    first: list[asyncio.Lock] = []
    second: list[asyncio.Lock] = []

    async def capture(target: list[asyncio.Lock]) -> None:
        target.append(bound.for_current_loop())

    asyncio.run(capture(first))
    # Keep the first lock referenced so the second cannot reuse its id.
    asyncio.run(capture(second))

    assert first[0] is not second[0]


def test_new_loop_is_not_blocked_by_old_loop_lock() -> None:
    bound = LoopBoundLock()

    async def hold() -> None:
        await bound.for_current_loop().acquire()

    asyncio.run(hold())

    async def acquire_new() -> None:
        async with asyncio.timeout(0.1):
            async with bound.for_current_loop():
                pass

    asyncio.run(acquire_new())


async def test_lock_serializes_tasks_in_one_loop() -> None:
    bound = LoopBoundLock()
    active = 0
    max_active = 0
    counter = 0

    async def worker() -> None:
        nonlocal active, max_active, counter
        async with bound.for_current_loop():
            active += 1
            max_active = max(max_active, active)
            value = counter
            await asyncio.sleep(0)
            counter = value + 1
            active -= 1

    await asyncio.gather(*(worker() for _ in range(5)))

    assert max_active == 1
    assert counter == 5


def test_no_running_loop_raises() -> None:
    bound = LoopBoundLock()
    with pytest.raises(RuntimeError, match="no running event loop"):
        bound.for_current_loop()


@pytest.mark.parametrize("relative", ["config_store.py", "db/revisioned_store.py"])
def test_migrated_stores_use_shared_loop_bound_lock(relative: str) -> None:
    source = (_SRC / relative).read_text(encoding="utf-8")
    assert "LoopBoundLock" in source
    assert "_reload_lock = LoopBoundLock()" in source
    assert "_reload_lock.for_current_loop()" in source
    assert "_lock_for_current_loop" not in source
    assert "_reload_lock_loop" not in source
    assert "asyncio.Lock()" not in source


@pytest.mark.parametrize("store_cls", [SkillCatalogStore, CatalogStore])
def test_catalog_stores_subclass_shared_revisioned_store(store_cls: type) -> None:
    assert issubclass(store_cls, RevisionedSnapshotStore)


@pytest.mark.parametrize("relative", ["skills/catalog_store.py", "mcps/catalog_store.py"])
def test_catalog_stores_do_not_copy_loop_bound_lock(relative: str) -> None:
    source = (_SRC / relative).read_text(encoding="utf-8")
    assert "LoopBoundLock" not in source
    assert "asyncio.Lock()" not in source
