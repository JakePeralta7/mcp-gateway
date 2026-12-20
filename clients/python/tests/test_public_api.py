"""The top-level package exports resolve and the version has one source."""

from __future__ import annotations

import importlib.metadata

import mcp_gateway_client


def test_every_export_resolves() -> None:
    missing = [name for name in mcp_gateway_client.__all__ if not hasattr(mcp_gateway_client, name)]
    assert missing == []


def test_all_has_no_duplicates() -> None:
    names = list(mcp_gateway_client.__all__)
    assert len(names) == len(set(names))


def test_version_comes_from_installed_metadata() -> None:
    assert mcp_gateway_client.__version__ == importlib.metadata.version("mcp-gateway-client")
    assert mcp_gateway_client.__version__ == "0.1.0"


def test_facades_and_registry_are_exported() -> None:
    assert mcp_gateway_client.McpGatewayClient is not None
    assert mcp_gateway_client.AsyncMcpGatewayClient is not None
    assert len(mcp_gateway_client.OPERATIONS) == 57
    assert mcp_gateway_client.default_registry().ids()
