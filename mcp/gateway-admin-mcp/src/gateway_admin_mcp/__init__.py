"""mcp-gateway admin MCP server (stdio).

The package wraps the public mcp-gateway REST API through
``mcp-gateway-client``. It is deliberately separate from the gateway's agent
data-plane endpoint (``/mcp/{agent_guid}``): admin tools are never added there.
"""

from __future__ import annotations

from ._version import __version__

__all__ = ["__version__"]
