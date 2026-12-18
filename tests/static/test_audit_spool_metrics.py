"""Service-free spool metrics/visibility tests (T28b): fake seams only.

Covers gauge values after scripted spool ops, replay drain-to-zero,
write/replay failure counters, metrics-never-raises, exactly-once
registration, and audit API spool_pending metadata (present when pending
or degraded, absent when clean, degraded 503 unchanged).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import mcp_gateway.audit.spool as spool_module
from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.spool import SpoolRelay
from mcp_gateway.metrics import registry

_BASE = 1_700_000_000.0


def _metric(name: str) -> float:
    value = registry.get_sample_value(name)
    return float(value) if value is not None else 0.0


class _FakeWriter:
    """Fake replay target: records inserts; ids in fail_ids always raise."""

    def __init__(self, fail_ids: set[str] | None = None) -> None:
        self.inserted: list[str] = []
        self._fail_ids = fail_ids or set()

    async def _do_insert(self, row: dict) -> None:
        if str(row.get("id")) in self._fail_ids:
            raise RuntimeError("insert failed")
        self.inserted.append(str(row.get("id")))


def _run(coro) -> bool:  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def _relay(tmp_path: Path, now: list[float], *, max_bytes: int = 0) -> SpoolRelay:
    return SpoolRelay(tmp_path / "spool.jsonl", max_bytes=max_bytes, clock=lambda: now[0])


def test_gauges_after_appends_count_bytes_oldest(tmp_path: Path) -> None:
    now = [_BASE + 120]
    relay = _relay(tmp_path, now)
    assert relay.write({"id": "a", "ts": _BASE})
    assert relay.write({"id": "b", "ts": _BASE + 60})
    assert relay.write({"id": "c"})  # no ts -> append clock (_BASE + 120)

    snapshot = relay.pending_snapshot(now=_BASE + 120)
    assert snapshot.pending_events == 3
    # Bytes are the LF-counted line lengths (text-mode CRLF translation on
    # Windows dev hosts is a pre-existing spool quirk; production is Linux).
    expected_bytes = sum(
        len((line + "\n").encode("utf-8"))
        for line in (tmp_path / "spool.jsonl").read_text(encoding="utf-8").splitlines()
    )
    assert snapshot.pending_bytes == expected_bytes
    assert snapshot.oldest_age_seconds == pytest.approx(120)
    # Gauges were published at the write seams (registry values, no scrape scan).
    assert _metric("gateway_audit_spool_size") == 3
    assert _metric("gateway_audit_spool_bytes") == snapshot.pending_bytes
    assert _metric("gateway_audit_spool_oldest_age_seconds") == pytest.approx(120)


def test_replay_drains_gauges_back_to_zero(tmp_path: Path) -> None:
    now = [_BASE + 30]
    relay = _relay(tmp_path, now)
    for row_id in ("a", "b", "c"):
        assert relay.write({"id": row_id})
    success_before = _metric("gateway_audit_spool_replay_success_total")
    writer = _FakeWriter()
    assert _run(relay.drain(writer)) is True  # type: ignore[arg-type]
    assert writer.inserted == ["a", "b", "c"]
    assert _metric("gateway_audit_spool_replay_success_total") - success_before == 3
    snapshot = relay.pending_snapshot(now=_BASE + 30)
    assert snapshot.pending_events == 0
    assert snapshot.pending_bytes == 0
    assert _metric("gateway_audit_spool_size") == 0
    assert _metric("gateway_audit_spool_bytes") == 0
    assert _metric("gateway_audit_spool_oldest_age_seconds") == 0


def test_replay_failure_counts_and_pending_remains(tmp_path: Path) -> None:
    now = [_BASE]
    relay = _relay(tmp_path, now)
    for row_id in ("a", "b", "c"):
        assert relay.write({"id": row_id})
    success_before = _metric("gateway_audit_spool_replay_success_total")
    failure_before = _metric("gateway_audit_spool_replay_failure_total")
    writer = _FakeWriter(fail_ids={"b"})
    assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    assert writer.inserted == ["a"]
    assert _metric("gateway_audit_spool_replay_success_total") - success_before == 1
    assert _metric("gateway_audit_spool_replay_failure_total") - failure_before == 1
    # Failing remainder (b, c) folded back: still pending, oldest unchanged.
    snapshot = relay.pending_snapshot(now=_BASE)
    assert snapshot.pending_events == 2
    assert relay.size() == 2


def test_partial_drain_oldest_age_anchors_to_surviving_row(tmp_path: Path) -> None:
    # Distinct-ts partial failure: a@T inserts, b@T+600 fails and folds
    # back. The pending oldest must re-anchor to b (age ~0 at T+600), not
    # keep a's instant (age 600) — and stay anchored to b on later ticks
    # while ClickHouse remains down (no self-perpetuating stale instant).
    now = [_BASE + 600]
    relay = _relay(tmp_path, now)
    assert relay.write({"id": "a", "ts": _BASE})
    assert relay.write({"id": "b", "ts": _BASE + 600})
    writer = _FakeWriter(fail_ids={"b"})
    assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    assert writer.inserted == ["a"]

    snapshot = relay.pending_snapshot(now=_BASE + 600)
    assert snapshot.pending_events == 1
    assert snapshot.oldest_age_seconds == pytest.approx(0)
    assert _metric("gateway_audit_spool_oldest_age_seconds") == pytest.approx(0)

    # Tick after the fold (CH still down): age grows from b's ts, not a's.
    now[0] = _BASE + 900
    relay.publish_pending()
    assert relay.pending_snapshot().oldest_age_seconds == pytest.approx(300)
    assert _metric("gateway_audit_spool_oldest_age_seconds") == pytest.approx(300)

    # A second failing drain (nothing handled) must not re-stale the anchor.
    assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    assert relay.pending_snapshot().oldest_age_seconds == pytest.approx(300)


def test_quarantine_prefix_then_failure_oldest_anchors_to_survivor(tmp_path: Path) -> None:
    # Poison row @T quarantines on its 5th attempt; the next row b@T+600
    # then fails and folds back. Oldest pending must anchor to b, proving
    # handled-prefix rows (quarantined here) never leak into the age.
    now = [_BASE + 600]
    relay = _relay(tmp_path, now)
    assert relay.write({"id": "poison", "ts": _BASE})
    assert relay.write({"id": "b", "ts": _BASE + 600})
    writer = _FakeWriter(fail_ids={"poison", "b"})
    for _ in range(4):
        assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    # 5th drain: poison quarantined (handled), b fails and folds back.
    assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    assert (tmp_path / "spool.jsonl.dead").exists()
    snapshot = relay.pending_snapshot(now=_BASE + 600)
    assert snapshot.pending_events == 1
    assert snapshot.oldest_age_seconds == pytest.approx(0)


def test_poison_row_replay_failures_then_quarantine(tmp_path: Path) -> None:
    now = [_BASE]
    relay = _relay(tmp_path, now)
    assert relay.write({"id": "poison"})
    failure_before = _metric("gateway_audit_spool_replay_failure_total")
    writer = _FakeWriter(fail_ids={"poison"})
    for _ in range(4):
        assert _run(relay.drain(writer)) is False  # type: ignore[arg-type]
    assert _run(relay.drain(writer)) is True  # type: ignore[arg-type]
    # Five failed attempts (the fifth quarantines), then nothing pending.
    assert _metric("gateway_audit_spool_replay_failure_total") - failure_before == 5
    assert relay.pending_snapshot(now=_BASE).pending_events == 0
    assert (tmp_path / "spool.jsonl.dead").exists()


def test_write_failure_increments_counter_and_never_raises(tmp_path: Path) -> None:
    now = [_BASE]
    relay = _relay(tmp_path, now)

    def _boom(rows: list[dict]) -> None:
        raise RuntimeError("disk on fire")

    relay._append_rows_locked = _boom  # type: ignore[method-assign]
    before = _metric("gateway_audit_spool_write_failures_total")
    assert relay.write({"id": "lost"}) is False
    assert _metric("gateway_audit_spool_write_failures_total") - before == 1


def test_metrics_failures_never_break_write_or_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [_BASE]
    relay = _relay(tmp_path, now)

    def _raise(*args: object) -> None:
        raise RuntimeError("metrics boom")

    monkeypatch.setattr(spool_module, "set_audit_spool_state", _raise)
    monkeypatch.setattr(spool_module, "record_audit_spool_replay_success", _raise)
    monkeypatch.setattr(spool_module, "record_audit_spool_replay_failure", _raise)
    monkeypatch.setattr(spool_module, "record_audit_spool_write_failure", _raise)
    # Write path persists and reports success despite metrics raising.
    assert relay.write({"id": "a"}) is True
    assert json.loads((tmp_path / "spool.jsonl").read_text().splitlines()[0])["id"] == "a"
    # Drain path completes despite metrics raising.
    writer = _FakeWriter()
    assert _run(relay.drain(writer)) is True  # type: ignore[arg-type]
    assert writer.inserted == ["a"]


def test_oldest_age_advances_on_tick_publish(tmp_path: Path) -> None:
    now = [_BASE]
    relay = _relay(tmp_path, now)
    assert relay.write({"id": "a"})
    assert relay.pending_snapshot().oldest_age_seconds == pytest.approx(0)
    now[0] = _BASE + 600  # relay tick 10 minutes later, no mutations
    relay.publish_pending()
    assert _metric("gateway_audit_spool_oldest_age_seconds") == pytest.approx(600)


def test_startup_seeding_publishes_pending(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    path.write_text(
        json.dumps({"id": "old", "ts": _BASE}) + "\n" + json.dumps({"id": "new"}) + "\n",
        encoding="utf-8",
    )
    now = [_BASE + 3600]
    relay = SpoolRelay(path, clock=lambda: now[0])
    snapshot = relay.pending_snapshot()
    assert snapshot.pending_events == 2
    assert snapshot.oldest_age_seconds == pytest.approx(3600)
    assert _metric("gateway_audit_spool_size") == 2


def test_cap_drop_advances_oldest_to_first_kept(tmp_path: Path) -> None:
    now = [_BASE + 1000]
    relay = _relay(tmp_path, now, max_bytes=300)
    for i in range(20):
        assert relay.write({"id": str(i), "ts": _BASE + i * 10, "pad": "x" * 40})
    lines = (tmp_path / "spool.jsonl").read_text(encoding="utf-8").splitlines()
    first_ts = float(json.loads(lines[0])["ts"])
    snapshot = relay.pending_snapshot(now=_BASE + 1000)
    assert snapshot.pending_events == relay.size() == len(lines)
    assert snapshot.oldest_age_seconds == pytest.approx(_BASE + 1000 - first_ts)


def test_new_metrics_registered_exactly_once() -> None:
    families: dict[str, str] = {}
    for family in registry.collect():
        assert family.name not in families  # no duplicate registration
        families[family.name] = family.type
    assert families["gateway_audit_spool_bytes"] == "gauge"
    assert families["gateway_audit_spool_oldest_age_seconds"] == "gauge"
    # Counter families drop the _total suffix in the client exposition.
    assert families["gateway_audit_spool_write_failures"] == "counter"
    assert families["gateway_audit_spool_replay_success"] == "counter"
    assert families["gateway_audit_spool_replay_failure"] == "counter"
    assert _metric("gateway_audit_spool_write_failures_total") >= 0


class _FakeAuditWriter:
    """Fake reader writer for query_audit: canned rows, configurable meta."""

    def __init__(self, meta: dict | None, *, fail: bool = False) -> None:
        self._meta = meta
        self._fail = fail

    async def query(self, sql: str, params: dict | None = None) -> list[dict]:
        if self._fail:
            raise RuntimeError("clickhouse down")
        if "GROUP BY" in sql:
            return []
        if "count()" in sql:
            return [{"count()": 0}]
        return []

    def spool_pending_meta(self) -> dict | None:
        return self._meta


def test_audit_api_meta_present_when_pending_and_absent_when_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mcp_gateway.api.audit_log as audit_api

    pending = {"pending_events": 7, "pending_bytes": 1234, "oldest_age_seconds": 42.0}
    monkeypatch.setattr(audit_api, "get_writer", lambda: _FakeAuditWriter(pending))
    result = asyncio.run(audit_api.query_audit())
    assert result["spool_pending"] == pending

    monkeypatch.setattr(audit_api, "get_writer", lambda: _FakeAuditWriter(None))
    clean = asyncio.run(audit_api.query_audit())
    assert "spool_pending" not in clean
    assert clean["total"] == 0 and clean["items"] == []


def test_audit_api_meta_fallback_via_spool_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    import mcp_gateway.api.audit_log as audit_api

    snapshot = SimpleNamespace(pending_events=2, pending_bytes=99, oldest_age_seconds=5.0)
    fake = SimpleNamespace(
        _spool=SimpleNamespace(pending_snapshot=lambda: snapshot),
        audit_readiness=lambda: "ok",
    )

    class _Writer(_FakeAuditWriter):
        spool_pending_meta = None  # type: ignore[assignment]

        def __init__(self) -> None:
            self._meta = None
            self._fail = False

    writer = _Writer()
    writer._spool = fake._spool  # type: ignore[attr-defined]
    writer.audit_readiness = fake.audit_readiness  # type: ignore[attr-defined]
    monkeypatch.setattr(audit_api, "get_writer", lambda: writer)
    result = asyncio.run(audit_api.query_audit())
    assert result["spool_pending"] == {
        "pending_events": 2,
        "pending_bytes": 99,
        "oldest_age_seconds": 5.0,
    }


def test_audit_api_degraded_still_503(monkeypatch: pytest.MonkeyPatch) -> None:
    import mcp_gateway.api.audit_log as audit_api

    monkeypatch.setattr(audit_api, "get_writer", lambda: _FakeAuditWriter(None, fail=True))
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(audit_api.query_audit())
    assert excinfo.value.status_code == 503


def test_real_writer_meta_pending_clean_and_degraded(tmp_path: Path) -> None:
    now = [_BASE]
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
    )
    writer._spool._clock = lambda: now[0]  # type: ignore[method-assign]
    writer._client = object()  # type: ignore[assignment]
    writer._schema_ready = True
    # Clean fast path: empty spool, writer ok -> no metadata.
    assert writer.spool_pending_meta() is None
    # Pending rows surface metadata even while the writer is ok.
    assert writer._spool.write({"id": "a", "ts": _BASE})
    meta = writer.spool_pending_meta()
    assert meta is not None and meta["pending_events"] == 1
    # Drained -> clean again.
    assert _run(writer._spool.drain(_FakeWriter())) is True  # type: ignore[arg-type]
    assert writer.spool_pending_meta() is None
    # Degraded writer (failure stamp uncleared) surfaces zero metadata.
    writer._breaker.clock = lambda: now[0]
    writer._breaker.stamp_failure()
    degraded = writer.spool_pending_meta()
    assert degraded is not None and degraded["pending_events"] == 0
