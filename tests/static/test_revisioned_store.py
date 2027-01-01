"""Unit tests for RevisionedSnapshotStore write-transaction ordering."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.db.revisioned import CATALOG_RESOURCE
from app.db.revisioned_store import RevisionedSnapshotStore


class _FakeTransaction:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def __aenter__(self) -> None:
        self._events.append("begin")

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._events.append("rollback" if exc_type is not None else "commit")
        return False


class _FakeSession:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def __aenter__(self) -> _FakeSession:
        self._events.append("session_enter")
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._events.append("session_exit")
        return False

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction(self._events)


class _FakeFactory:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    def __call__(self) -> _FakeSession:
        return _FakeSession(self._events)


class _FakeStore(RevisionedSnapshotStore[dict[str, int]]):
    resource = CATALOG_RESOURCE
    reload_label = "fake catalog"
    reload_log = logging.getLogger(__name__)
    reload_without_factory_message = "fake store has no session factory"

    def __init__(self) -> None:
        super().__init__()
        self.events: list[str] = []
        self.reload_calls = 0

    async def _lock_state(self, db: Any, expected_revision: int | None) -> int:
        self.events.append(f"lock:{expected_revision}")
        return 7

    async def _bump_state(self, db: Any, current_revision: int) -> int:
        self.events.append(f"bump:{current_revision}")
        return current_revision + 1

    async def reload(self, factory: Any = None) -> None:
        self.events.append("reload")
        self.reload_calls += 1


async def test_write_transaction_commits_bumps_then_reloads() -> None:
    store = _FakeStore()
    factory = _FakeFactory(store.events)

    async with store._write_transaction(3, factory) as (db, current):  # type: ignore[arg-type]
        assert current == 7
        assert db is not None
        store.events.append("mutate")

    assert store.reload_calls == 1
    assert store.events == [
        "session_enter",
        "begin",
        "lock:3",
        "mutate",
        "bump:7",
        "commit",
        "session_exit",
        "reload",
    ]


async def test_write_transaction_rolls_back_and_skips_reload_on_error() -> None:
    store = _FakeStore()
    factory = _FakeFactory(store.events)

    with pytest.raises(RuntimeError, match="boom"):
        async with store._write_transaction(3, factory):  # type: ignore[arg-type]
            store.events.append("mutate")
            raise RuntimeError("boom")

    assert store.reload_calls == 0
    assert store.events == [
        "session_enter",
        "begin",
        "lock:3",
        "mutate",
        "rollback",
        "session_exit",
    ]


class _BareStore(RevisionedSnapshotStore[dict[str, int]]):
    resource = CATALOG_RESOURCE
    reload_label = "bare catalog"
    reload_log = logging.getLogger(__name__)
    reload_without_factory_message = "bare store has no session factory"


async def test_missing_factory_error_messages() -> None:
    store = _BareStore()

    with pytest.raises(RuntimeError, match="bare store has no session factory"):
        await store.reload()

    with pytest.raises(RuntimeError, match="session factory is not configured"):
        async with store._write_transaction(0):
            pass
