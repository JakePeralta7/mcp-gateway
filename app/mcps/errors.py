"""Domain errors for manager-owned runtime access.

The manager translates container-runtime adapter errors into these, so API
routers can map HTTP responses without importing runtime types.
"""

from __future__ import annotations


class McpImageUnavailable(Exception):
    """The MCP image is missing locally and pulling is disallowed."""


class McpImagePullFailed(Exception):
    """The MCP image could not be pulled from the registry."""
