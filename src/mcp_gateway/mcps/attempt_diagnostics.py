"""Structured diagnostics for a failed MCP connection attempt.

Extracted from ``McpManager`` so the attempt driver (now ``McpLifecycle``) and
the manager's admin test/preflight paths share one mapping without a
manager <-> lifecycle import cycle.
"""

from __future__ import annotations

from mcp_gateway.mcps.connection import McpConnectionFailed
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
)

PHASE_FAILURE_CODES = {
    "run": "run_failed",
    "container_start": "container_start_failed",
    "initialize": "initialize_failed",
    "list_tools": "list_tools_failed",
}


def diagnostic_for_exception(
    exc: Exception, cfg: ContainerConfig, phase: str, generic_code: str | None = None
) -> McpDiagnostic:
    """Map a launch/connection exception to a structured diagnostic.

    ``phase`` is the phase the caller was in; ``generic_code`` refines the
    fallback for unexpected errors (connect uses phase-specific codes, test
    always uses ``run_failed``).
    """
    if isinstance(exc, McpConnectionFailed):
        return exc.diagnostic
    if isinstance(exc, ImageNotAvailable):
        code = "image_not_found"
    elif isinstance(exc, ImagePullFailed):
        code = "image_pull_failed"
    elif isinstance(exc, ContainerRuntimeTimeout):
        code = "runtime_timeout"
    elif isinstance(exc, (ContainerStartFailed, McpEndpointNotReady)):
        code = (
            "container_start_failed"
            if isinstance(exc, ContainerStartFailed)
            else "container_not_ready"
        )
    else:
        code = generic_code or "run_failed"
    image = cfg.image_ref()
    return McpDiagnostic(
        code=code,
        message=str(exc),
        phase=phase,
        executable=image,
        container={"image": image},
    )
