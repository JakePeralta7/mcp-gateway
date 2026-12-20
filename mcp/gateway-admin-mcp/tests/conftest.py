"""Test isolation: reset the process-wide runtime state after every test."""

from __future__ import annotations

import pytest

from gateway_admin_mcp import runtime


@pytest.fixture
def writes_on():
    """Enable writes for one test (both the read-only and scope switches)."""
    runtime.set_read_only(False)
    runtime.set_token_write_scope(True)
    yield
    runtime.set_read_only(True)
    runtime.set_token_write_scope(False)


@pytest.fixture(autouse=True)
def _reset_runtime_state():
    yield
    runtime.set_client(None)
    runtime.set_read_only(True)
    runtime.set_token_write_scope(False)
    runtime.set_max_rows(runtime.DEFAULT_MAX_ROWS)
    runtime.configure_secrets([])
