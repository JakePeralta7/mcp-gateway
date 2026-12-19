"""Isolated unit tests for the audit circuit breaker state machine.

The breaker is the half-open gate that keeps a ClickHouse outage from
stalling every audit insert: failures stamp a window, the window admits a
single probe, and only a confirmed success restores readiness. These tests
drive it with a fake clock - no ClickHouse, spool, asyncio or metrics.
"""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.audit.breaker import (
    _BREAKER_WINDOW_SECONDS,
    AuditCircuitBreaker,
)


class _Clock:
    """Minimal injectable monotonic clock."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _breaker(
    *, window_seconds: float | None = None, now: float = 1000.0
) -> tuple[AuditCircuitBreaker, _Clock]:
    clock = _Clock(now)
    if window_seconds is None:
        return AuditCircuitBreaker(clock=clock), clock
    return AuditCircuitBreaker(clock=clock, window_seconds=window_seconds), clock


def test_initially_closed_with_no_failure() -> None:
    breaker, _clock = _breaker()
    assert breaker.window_seconds == _BREAKER_WINDOW_SECONDS
    assert breaker.is_open() is False
    assert breaker.has_failure is False
    assert breaker.probe_in_flight is False


def test_stamp_failure_opens_within_window() -> None:
    breaker, clock = _breaker()
    breaker.stamp_failure()
    assert breaker.has_failure is True
    assert breaker.is_open() is True
    clock.now += 1
    assert breaker.is_open() is True


def test_exact_window_boundary_admits_probe_but_keeps_failure() -> None:
    breaker, clock = _breaker()
    breaker.stamp_failure()
    clock.now += breaker.window_seconds - 0.001
    assert breaker.is_open() is True
    # Strict comparison: at exactly the window the half-open probe is admitted.
    clock.now += 0.001
    assert breaker.is_open() is False
    # Window expiry alone never restores readiness.
    assert breaker.has_failure is True


def test_begin_probe_without_stamp_changes_nothing() -> None:
    breaker, _clock = _breaker()
    assert breaker.begin_probe() is False
    assert breaker.probe_in_flight is False
    assert breaker.is_open() is False


def test_begin_probe_holds_open_past_window_expiry() -> None:
    breaker, clock = _breaker()
    breaker.stamp_failure()
    clock.now += breaker.window_seconds + 1
    assert breaker.is_open() is False
    assert breaker.begin_probe() is True
    assert breaker.probe_in_flight is True
    # The in-flight probe keeps concurrent callers fast-failing even though
    # the stamp itself is now outside its window.
    assert breaker.is_open() is True
    assert breaker.has_failure is True


def test_end_probe_clears_only_probe_and_is_idempotent() -> None:
    breaker, clock = _breaker()
    breaker.stamp_failure()
    assert breaker.begin_probe() is True
    breaker.end_probe()
    assert breaker.probe_in_flight is False
    assert breaker.has_failure is True
    assert breaker.is_open() is True
    breaker.end_probe()  # idempotent
    assert breaker.probe_in_flight is False
    clock.now += breaker.window_seconds
    assert breaker.is_open() is False


def test_note_success_clears_stamp_and_probe() -> None:
    breaker, _clock = _breaker()
    breaker.stamp_failure()
    assert breaker.begin_probe() is True
    breaker.note_success()
    assert breaker.has_failure is False
    assert breaker.probe_in_flight is False
    assert breaker.is_open() is False


def test_injected_clock_and_widened_window_are_honored() -> None:
    breaker, clock = _breaker(window_seconds=90.0)
    assert breaker.window_seconds == 90.0
    breaker.stamp_failure()
    clock.now += 89.0
    assert breaker.is_open() is True
    clock.now += 1.0
    assert breaker.is_open() is False
    assert breaker.has_failure is True


def test_module_has_no_runtime_dependencies() -> None:
    import mcp_gateway.audit.breaker as breaker_module

    source = Path(breaker_module.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module)
    forbidden = {
        "asyncio",
        "clickhouse_connect",
        "mcp_gateway.audit.spool",
        "mcp_gateway.metrics",
    }
    assert not imported & forbidden, f"breaker must stay dependency-free: {imported & forbidden}"
