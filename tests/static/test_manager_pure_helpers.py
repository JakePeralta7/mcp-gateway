"""Behavioral goldens for the pure module-level helpers in mcps/manager.py.

The OOP-13 split moves these helpers into collaborator modules; these tests pin
their current behavior so the move stays behavior-preserving. They deliberately
do not touch McpStatus, handle fields or runtime exception inheritance -- those
surfaces are owned by other in-flight OOP-13 branches.
"""

from __future__ import annotations

import pytest
from mcp.types import Resource, Tool, ToolAnnotations

from mcp_gateway.mcps.attempt_diagnostics import diagnostic_for_exception
from mcp_gateway.mcps.connection import McpConnectionFailed
from mcp_gateway.mcps.connection_runner import _definition_hash, _tool_definition_hash
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.filtering import _invalid_tool_name_reason
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
)

_CFG = ContainerConfig(image="example/mcp")
_PHASE = "run"


@pytest.mark.parametrize(
    ("exc", "generic_code", "expected_code"),
    [
        (ImageNotAvailable("missing"), None, "image_not_found"),
        (ImagePullFailed("denied"), None, "image_pull_failed"),
        (ContainerRuntimeTimeout("slow"), None, "runtime_timeout"),
        (ContainerStartFailed("boom"), None, "container_start_failed"),
        (McpEndpointNotReady("never"), None, "container_not_ready"),
        (RuntimeError("x"), None, "run_failed"),
        (RuntimeError("x"), "connect_failed", "connect_failed"),
    ],
    ids=[
        "image-not-available",
        "image-pull-failed",
        "runtime-timeout",
        "container-start-failed",
        "endpoint-not-ready",
        "generic-run-failed",
        "generic-connect-failed",
    ],
)
def test_diagnostic_code_mapping_is_characterized(
    exc: Exception, generic_code: str | None, expected_code: str
) -> None:
    diag = diagnostic_for_exception(exc, _CFG, _PHASE, generic_code)
    assert diag.code == expected_code
    assert diag.message == str(exc)
    assert diag.phase == _PHASE
    assert diag.executable == _CFG.image_ref()
    assert diag.container == {"image": _CFG.image_ref()}


def test_connection_failed_keeps_its_diagnostic() -> None:
    diag = McpDiagnostic(code="connect_failed", message="boom", phase="connect")
    exc = McpConnectionFailed(diag)
    assert diagnostic_for_exception(exc, _CFG, "connect") is diag


@pytest.mark.parametrize(
    ("tool_name", "expected_fragment"),
    [
        ("echo", None),
        ("bad name", "outside [A-Za-z0-9._-]"),
        ("a" * 124, "over the 128-char limit"),
        ("a" * 100, None),
    ],
    ids=["valid", "invalid-charset", "too-long-when-namespaced", "long-but-valid"],
)
def test_invalid_tool_name_reason_is_characterized(
    tool_name: str, expected_fragment: str | None
) -> None:
    reason = _invalid_tool_name_reason(tool_name, "ws", "mcp")
    if expected_fragment is None:
        assert reason is None
    else:
        assert reason is not None
        assert expected_fragment in reason


def test_tool_definition_hash_golden() -> None:
    tool = Tool(
        name="echo",
        description="Echo text back",
        inputSchema={"type": "object", "properties": {"text": {"type": "string"}}},
        annotations=ToolAnnotations(title="Echo", readOnlyHint=True),
    )
    # Captured on unmodified main @ 6de5d13; never change it in this task.
    assert (
        _tool_definition_hash(tool)
        == "c84e45fcde33914f65bc8fd59687f4779483b81cfb8018747655ab9da8f2975a"
    )


def test_definition_hash_golden() -> None:
    resource = Resource(uri="file:///tmp/x", name="x", title="X", mimeType="text/plain")
    # Captured on unmodified main @ 6de5d13; never change it in this task.
    assert (
        _definition_hash(resource)
        == "0daedfaafc719f665eaaa05add33597582797fa7596d8fb08c8a5a84f5ed60ba"
    )
