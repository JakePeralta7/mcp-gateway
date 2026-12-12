"""Service-free spool tests: cap, malformed lines, poison quarantine, resume.

The real-ClickHouse variants (batched dedup query count, poison quarantine
and checkpoint resume against audit_logs) live in tests/e2e/test_ha_safety.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest

from mcp_gateway.audit.spool import SpoolRelay


class _FakeWriter:
    """Records inserts; ids in ``fail_ids`` always raise (poison rows)."""

    def __init__(self, fail_ids: set[str] | None = None) -> None:
        self.inserted: list[str] = []
        self._fail_ids = fail_ids or set()

    async def _do_insert(self, row: dict) -> None:
        if str(row.get("id")) in self._fail_ids:
            raise RuntimeError("insert failed")
        self.inserted.append(str(row.get("id")))


def _run(coro) -> bool:  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_size_counter_tracks_appends_and_folds(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path)
    assert relay.size() == 0
    relay.write({"id": "a"})
    relay.write({"id": "b"})
    assert relay.size() == 2
    # A new relay seeds its counter from the existing file at startup.
    assert SpoolRelay(path).size() == 2

    writer = _FakeWriter(fail_ids={"b"})
    assert _run(relay.drain(writer)) is False
    assert writer.inserted == ["a"]
    # The failing remainder is folded back into the active spool.
    assert relay.size() == 1
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == ["b"]


def test_malformed_lines_are_skipped_and_counted(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    path.write_text(
        '{"id": "one"}\nnot json at all\n{"id": "two"}\n[1, 2]\n', encoding="utf-8"
    )
    relay = SpoolRelay(path)
    assert relay.size() == 4  # counter counts physical non-blank lines
    writer = _FakeWriter()
    assert _run(relay.drain(writer)) is True
    assert writer.inserted == ["one", "two"]
    assert relay.malformed_lines_total == 2
    assert relay.size() == 0


def test_poison_row_quarantined_after_max_attempts(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path)
    relay.write({"id": "poison"})
    relay.write({"id": "after-1"})
    relay.write({"id": "after-2"})
    writer = _FakeWriter(fail_ids={"poison"})

    # Attempts 1..4 stop at the poison row; later rows do not drain yet.
    for _ in range(4):
        assert _run(relay.drain(writer)) is False
        assert writer.inserted == []
        assert relay.size() == 3

    # The 5th failed attempt quarantines the row and the drain continues.
    assert _run(relay.drain(writer)) is True
    assert writer.inserted == ["after-1", "after-2"]
    assert relay.size() == 0
    dead = tmp_path / "spool.jsonl.dead"
    assert json.loads(dead.read_text(encoding="utf-8"))["id"] == "poison"


def test_cap_drops_oldest_rows(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path, max_bytes=300)
    for i in range(20):
        assert relay.write({"id": str(i), "pad": "x" * 40})
    lines = path.read_text(encoding="utf-8").splitlines()
    remaining = [json.loads(line)["id"] for line in lines]
    # Oldest rows were dropped; what remains is a suffix of the written ids.
    assert remaining == [str(i) for i in range(20 - len(remaining), 20)]
    assert remaining[0] != "0"
    assert path.stat().st_size <= 300
    # The incremental counter stays in sync with the physical file.
    assert relay.size() == len(lines)


def test_checkpoint_resume_skips_already_processed_rows(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    rows = [{"id": f"r{i}"} for i in range(1, 6)]
    draining = tmp_path / f"{path.name}.draining-deadbeef"
    raw_lines = [(json.dumps(row) + "\n").encode() for row in rows]
    draining.write_bytes(b"".join(raw_lines))
    offset = len(raw_lines[0]) + len(raw_lines[1])
    (tmp_path / f"{draining.name}.checkpoint.json").write_text(
        json.dumps({"offset": offset, "row_key": None, "attempts": 0}), encoding="utf-8"
    )

    # Recovery at construction folds back only the un-checkpointed remainder.
    relay = SpoolRelay(path)
    assert relay.size() == 3
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == [
        "r3",
        "r4",
        "r5",
    ]
    assert not draining.exists()

    writer = _FakeWriter()
    assert _run(relay.drain(writer)) is True
    assert writer.inserted == ["r3", "r4", "r5"]


def test_checkpoint_poison_attempts_survive_recovery(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    poison_line = (json.dumps({"id": "poison"}) + "\n").encode()
    draining = tmp_path / f"{path.name}.draining-deadbeef"
    draining.write_bytes(poison_line + b'{"id": "good"}\n')
    row_key = hashlib.sha256(poison_line.strip()).hexdigest()
    (tmp_path / f"{draining.name}.checkpoint.json").write_text(
        json.dumps({"offset": 0, "row_key": row_key, "attempts": 4}), encoding="utf-8"
    )

    relay = SpoolRelay(path)
    writer = _FakeWriter(fail_ids={"poison"})
    # The checkpoint carried 4 attempts, so this drain quarantines the row
    # (5th failure) instead of stopping, and the good row behind it drains.
    assert _run(relay.drain(writer)) is True
    assert writer.inserted == ["good"]
    assert json.loads((tmp_path / "spool.jsonl.dead").read_text())["id"] == "poison"


_UUID_A = "11111111-1111-4111-8111-111111111111"
_UUID_B = "22222222-2222-4222-8222-222222222222"
_UUID_C = "33333333-3333-4333-8333-333333333333"


def test_batched_dedup_one_query_per_chunk(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path)
    for row_id in (_UUID_A, _UUID_B, _UUID_A, _UUID_C, _UUID_B):
        relay.write({"id": row_id})

    calls: list[list[str]] = []

    class DedupWriter(_FakeWriter):
        async def _existing_ids(self, ids: list[str]) -> set[str]:
            calls.append(list(ids))
            return {_UUID_B}

    writer = DedupWriter()
    assert _run(relay.drain(writer)) is True  # type: ignore[arg-type]
    # One IN query for the whole (sub-chunk) drain, and rows already in
    # ClickHouse (B) plus same-drain repeats (A) are inserted only once.
    assert calls == [[_UUID_A, _UUID_B, _UUID_A, _UUID_C, _UUID_B]]
    assert writer.inserted == [_UUID_A, _UUID_C]
    assert relay.size() == 0


def test_invalid_uuid_id_is_bad_line_with_dedup_hook(tmp_path: Path) -> None:
    # With a dedup hook, a present-but-invalid UUID id is counted like a
    # malformed line and skipped (it can never insert into the UUID column);
    # writers without a hook keep the old format-agnostic behaviour, as the
    # other fake-writer tests above show (ids like "one"/"poison" drain fine).
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path)
    relay.write({"id": "not-a-uuid"})
    relay.write({"id": _UUID_A})

    class DedupWriter(_FakeWriter):
        async def _existing_ids(self, ids: list[str]) -> set[str]:
            return set()

    writer = DedupWriter()
    assert _run(relay.drain(writer)) is True  # type: ignore[arg-type]
    assert writer.inserted == [_UUID_A]
    assert relay.malformed_lines_total == 1
    assert relay.size() == 0


def test_spool_flock_held_by_another_process_fails_fast(tmp_path: Path) -> None:
    # POSIX-only: Windows dev hosts have no fcntl, so the lock is a no-op
    # there (production runs in Linux containers where flock exists).
    fcntl = pytest.importorskip("fcntl")
    path = tmp_path / "spool.jsonl"
    lock_path = tmp_path / "spool.jsonl.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Simulates a second gateway process (duplicate REPLICA_ID) already
        # owning this spool: construction must fail fast and loud.
        with pytest.raises(RuntimeError, match="held by another process"):
            SpoolRelay(path)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    # Once released, the relay constructs normally.
    relay = SpoolRelay(path)
    relay.close()


def test_spool_lock_shared_in_process_and_released_on_close(tmp_path: Path) -> None:
    fcntl = pytest.importorskip("fcntl")
    path = tmp_path / "spool.jsonl"
    lock_path = tmp_path / "spool.jsonl.lock"
    first = SpoolRelay(path)
    second = SpoolRelay(path)  # same process: shares the lock, must not fail
    second.close()
    # Still held (refcount > 0) by the first relay.
    fd = os.open(lock_path, os.O_RDWR)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)
    first.close()
    first.close()  # idempotent
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released: now succeeds
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
