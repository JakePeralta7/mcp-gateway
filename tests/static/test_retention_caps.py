"""Service-free checks for finite retention defaults and caps (T68c, DP8).

Covers: finite code defaults for fresh installs (audit spool cap, catalog
revision window), spool cap enforcement semantics (drop-oldest, metered),
and the catalog-revision trim window (promoted + newest eligible kept,
pinned revisions never deleted). Seeding behaviour (fresh installs seed
the finite defaults; a persisted unbounded spool value survives) is pinned
in test_audit_retention.py next to the T20 90-day seeding tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from mcp_gateway.audit.spool import SpoolRelay
from mcp_gateway.config import Settings
from mcp_gateway.config_registry import CONFIG_SPECS, STATIC_DEFAULTS
from mcp_gateway.db.retention import (
    select_catalog_revision_trim_ids,
    trim_old_catalog_revisions,
)
from mcp_gateway.metrics import registry

_PROMOTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _metric(name: str) -> float:
    value = registry.get_sample_value(name)
    return float(value) if value is not None else 0.0


# -- finite code defaults (new installs) --------------------------------------


def test_fresh_settings_have_finite_retention_caps() -> None:
    fresh = Settings(_env_file=None)
    assert fresh.audit_spool_max_mb == 100
    assert fresh.catalog_revision_retention == 5
    # Registry parity: seed defaults and spec defaults agree with Settings.
    assert STATIC_DEFAULTS["audit_spool_max_mb"] == 100
    assert STATIC_DEFAULTS["catalog_revision_retention"] == 5
    assert CONFIG_SPECS["audit_spool_max_mb"].default == 100
    assert CONFIG_SPECS["catalog_revision_retention"].default == 5
    # 0 remains the deliberate opt-out for both knobs.
    assert CONFIG_SPECS["audit_spool_max_mb"].minimum == 0
    assert CONFIG_SPECS["catalog_revision_retention"].minimum == 0
    # Spool writer is built at startup (restart-required); the catalog window
    # is read at each promotion/trim so it hot-reloads like the other sweeps.
    assert CONFIG_SPECS["audit_spool_max_mb"].restart_required is True
    assert CONFIG_SPECS["catalog_revision_retention"].restart_required is False


# -- spool cap enforcement -----------------------------------------------------


def _write_padded(relay: SpoolRelay, count: int) -> None:
    for i in range(count):
        assert relay.write({"id": str(i), "pad": "x" * 100})


def _spooled_ids(path: Path) -> list[str]:
    import json

    return [
        str(json.loads(line)["id"])
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_spool_cap_drops_oldest_keeps_newest_and_stays_bounded(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path, max_bytes=300)
    dropped_before = _metric("gateway_audit_spool_dropped_total")
    _write_padded(relay, 10)
    ids = _spooled_ids(path)
    # Suffix property: no gaps, newest row present, oldest rows gone.
    assert ids == [str(i) for i in range(int(ids[0]), 10)]
    assert "0" not in ids
    assert relay.pending_snapshot().pending_bytes <= 300
    assert _metric("gateway_audit_spool_dropped_total") - dropped_before > 0


def test_spool_at_or_below_cap_is_untouched(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path, max_bytes=10_000)
    dropped_before = _metric("gateway_audit_spool_dropped_total")
    _write_padded(relay, 3)
    assert _spooled_ids(path) == ["0", "1", "2"]
    assert _metric("gateway_audit_spool_dropped_total") - dropped_before == 0


def test_spool_disabled_cap_is_unbounded(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path, max_bytes=0)
    dropped_before = _metric("gateway_audit_spool_dropped_total")
    _write_padded(relay, 10)
    assert _spooled_ids(path) == [str(i) for i in range(10)]
    assert _metric("gateway_audit_spool_dropped_total") - dropped_before == 0


# -- catalog trim selection (pure) ---------------------------------------------


def _row(
    row_id: int,
    *,
    state: str = "superseded",
    promoted_at: datetime | None = None,
    recheck: str = "complete",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=row_id, state=state, promoted_at=promoted_at, hitl_recheck_status=recheck
    )


def _trim(rows, **kwargs):  # type: ignore[no-untyped-def]
    return select_catalog_revision_trim_ids(
        rows,  # type: ignore[arg-type]
        promoted_revision_id=kwargs.get("promoted"),
        previous_promoted_revision_id=kwargs.get("previous"),
        keep_previous=kwargs.get("keep", 5),
    )


def test_trim_keeps_promoted_and_five_newest_eligible() -> None:
    rows = [_row(i) for i in range(1, 10)]
    # promoted=9 (also latest), previous=8: eligible 1..7, keep newest 5.
    assert _trim(rows, promoted=9, previous=8) == [1, 2]


def test_trim_exactly_five_eligible_deletes_nothing() -> None:
    rows = [_row(i) for i in range(1, 7)]
    assert _trim(rows, promoted=6) == []


def test_trim_never_deletes_previous_pointer_even_when_old() -> None:
    rows = [_row(i) for i in range(1, 11)]
    # previous=2 is outside the newest-5 eligible window but stays pinned.
    deleted = _trim(rows, promoted=10, previous=2)
    assert deleted == [1, 3, 4]
    assert 2 not in deleted


def test_trim_never_deletes_revision_with_inflight_recheck() -> None:
    rows = [_row(i) for i in range(1, 10)]
    rows[0] = _row(1, promoted_at=_PROMOTED_AT, recheck="pending")
    deleted = _trim(rows, promoted=9)
    assert deleted == [2, 3]
    assert 1 not in deleted


def test_trim_never_deletes_latest_revision_anchor() -> None:
    rows = [_row(i, state="staged") for i in range(1, 9)]
    deleted = _trim(rows, promoted=3)
    assert deleted == [1]
    assert 8 not in deleted  # latest: startup-sync hash anchor
    assert 3 not in deleted  # promoted


def test_trim_eligible_pool_includes_staged_and_rejected() -> None:
    rows = [_row(i) for i in range(1, 9)]
    rows[0] = _row(1, state="staged")
    rows[1] = _row(2, state="rejected")
    assert _trim(rows, promoted=8) == [1, 2]


def test_trim_disabled_keeps_everything() -> None:
    rows = [_row(i) for i in range(1, 20)]
    assert _trim(rows, promoted=19, keep=0) == []


# -- catalog trim (async wrapper, fake session) --------------------------------


class _ScalarResult:
    def __init__(self, value) -> None:  # type: ignore[no-untyped-def]
        self._value = value

    def scalar_one_or_none(self):  # type: ignore[no-untyped-def]
        return self._value


class _RowsResult:
    def __init__(self, rows) -> None:  # type: ignore[no-untyped-def]
        self._rows = rows

    def scalars(self) -> _RowsResult:
        return self

    def all(self) -> list:  # type: ignore[type-arg]
        return list(self._rows)


class _FakeTrimSession:
    """Minimal session stand-in for trim_old_catalog_revisions."""

    def __init__(self, results) -> None:  # type: ignore[no-untyped-def]
        self._results = list(results)
        self.statements: list = []
        self.committed = False

    async def execute(self, statement):  # type: ignore[no-untyped-def]
        self.statements.append(statement)
        return self._results.pop(0)

    async def commit(self) -> None:
        self.committed = True


def _state(promoted, previous):  # type: ignore[no-untyped-def]
    return SimpleNamespace(promoted_revision_id=promoted, previous_promoted_revision_id=previous)


def test_trim_async_deletes_beyond_window_without_committing() -> None:
    import asyncio

    rows = [_row(i) for i in range(1, 10)]
    session = _FakeTrimSession([_ScalarResult(_state(9, 8)), _RowsResult(rows), object()])
    deleted = asyncio.run(trim_old_catalog_revisions(session, keep_previous=5))  # type: ignore[arg-type]
    assert deleted == 2
    assert len(session.statements) == 3
    delete_stmt = session.statements[2]
    compiled = delete_stmt.compile()
    assert any(value == [1, 2] for value in compiled.params.values())
    assert "mcp_catalog_revisions" in str(delete_stmt)
    # Caller owns the transaction: the helper must not commit.
    assert session.committed is False


def test_trim_async_at_window_deletes_nothing() -> None:
    import asyncio

    rows = [_row(i) for i in range(1, 7)]
    session = _FakeTrimSession([_ScalarResult(_state(6, None)), _RowsResult(rows)])
    assert asyncio.run(trim_old_catalog_revisions(session, keep_previous=5)) == 0  # type: ignore[arg-type]
    assert len(session.statements) == 2  # state + rows, no DELETE


def test_trim_async_disabled_never_queries() -> None:
    import asyncio

    session = _FakeTrimSession([])
    assert asyncio.run(trim_old_catalog_revisions(session, keep_previous=0)) == 0  # type: ignore[arg-type]
    assert session.statements == []
