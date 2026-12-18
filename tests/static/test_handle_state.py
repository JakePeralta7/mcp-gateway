"""McpHandle connection-state vocabulary and invariant (OOP-13 F3).

Service-free: no DB, Docker or network. The last test is a ratchet over
every handle.status literal in src/ so a new state cannot appear as a
bare string in a claimed file.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_gateway.mcps.handle import McpHandle, McpStatus

_SRC = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"
_ASSIGN_OR_COMPARE = re.compile(r'(?:handle|self)\.status\s*(?:==|!=|=)\s*"([^"]+)"')
_NOT_IN = re.compile(r"(?:handle|self)\.status\s+not\s+in\s+\(([^)]*)\)")


def _handle() -> McpHandle:
    return McpHandle(
        mcp=SimpleNamespace(id=1, workspace_id=1, name="alpha"),  # type: ignore[arg-type]
        slug="alpha",
        ws_slug="ws",
    )


def _session() -> Any:
    return object()


def test_enum_is_the_connection_vocabulary() -> None:
    assert {state.value for state in McpStatus} == {
        "registered",
        "connecting",
        "connected",
        "failed",
        "stopped",
    }


def test_mark_connected_sets_status_and_session() -> None:
    handle = _handle()
    handle.mark_connected(_session())
    assert handle.status == "connected"
    assert handle.status_state is McpStatus.CONNECTED
    assert handle.connected is True


def test_connected_transition_reuses_an_existing_session() -> None:
    handle = _handle()
    handle.session = _session()
    handle.transition(McpStatus.CONNECTED)
    assert handle.connected is True


def test_connected_without_a_session_is_rejected() -> None:
    handle = _handle()
    with pytest.raises(ValueError, match="requires a live session"):
        handle.transition(McpStatus.CONNECTED)


def test_non_connected_transitions_clear_the_session() -> None:
    for state in (McpStatus.CONNECTING, McpStatus.FAILED, McpStatus.STOPPED):
        handle = _handle()
        handle.mark_connected(_session())
        handle.transition(state)
        assert handle.session is None
        assert handle.status_state is state
        assert handle.connected is False


def test_mark_helpers_own_the_invariant() -> None:
    handle = _handle()
    handle.mark_connected(_session())
    handle.mark_failed()
    assert (handle.status_state, handle.session, handle.connected) == (
        McpStatus.FAILED,
        None,
        False,
    )
    handle.mark_connected(_session())
    handle.mark_stopped()
    assert (handle.status_state, handle.session, handle.connected) == (
        McpStatus.STOPPED,
        None,
        False,
    )
    handle.mark_connected(_session())
    handle.mark_connecting()
    assert (handle.status_state, handle.session, handle.connected) == (
        McpStatus.CONNECTING,
        None,
        False,
    )


def test_legacy_string_writes_still_normalize() -> None:
    handle = _handle()
    handle.status = "failed"
    assert handle.status_state is McpStatus.FAILED
    assert handle.connected is False


def test_unknown_status_is_rejected_by_the_state_view() -> None:
    handle = _handle()
    handle.status = "draining"
    with pytest.raises(ValueError):
        _ = handle.status_state


def test_connected_truth_table_matches_the_base_implementation() -> None:
    # Characterization: for every legal literal and both session shapes
    # `connected` stays `status == "connected" and session is not None`.
    for status in [state.value for state in McpStatus]:
        for session in (None, _session()):
            handle = _handle()
            handle.status = status
            handle.session = session
            assert handle.connected == (status == "connected" and session is not None)


def test_every_handle_status_literal_is_a_member() -> None:
    literals: set[str] = set()
    for path in _SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        literals.update(_ASSIGN_OR_COMPARE.findall(text))
        for group in _NOT_IN.findall(text):
            literals.update(re.findall(r'"([^"]+)"', group))
    assert literals, "no handle.status literals found - update the ratchet"
    unknown = literals - {state.value for state in McpStatus}
    assert not unknown, f"handle.status literals outside McpStatus: {sorted(unknown)}"
