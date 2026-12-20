"""Seed a live mcp-gateway for the opt-in admin-MCP integration suite.

Requires ``MCP_GATEWAY_URL`` and a write-scope ``MCP_GATEWAY_API_TOKEN``; the
token is read from the environment only and never printed. Creates one
workspace named ``eab80-admin-mcp-<hex>`` plus a policy in it, then prints the
workspace name so the tests can discover it by prefix (never by hardcoded id).

    uv run python evals/seed.py

This is a local developer tool, not part of the server: it talks to the REST
API through mcp-gateway-client and does not import the MCP.
"""

from __future__ import annotations

import os
import secrets

from mcp_gateway_client import McpGatewayClient
from mcp_gateway_client.models import PolicyIn, WorkspaceIn
from pydantic import SecretStr

PREFIX = "eab80-admin-mcp"


def main() -> int:
    url = os.environ.get("MCP_GATEWAY_URL", "").strip()
    token = os.environ.get("MCP_GATEWAY_API_TOKEN", "").strip()
    if not url or not token:
        print("MCP_GATEWAY_URL and MCP_GATEWAY_API_TOKEN are required")
        return 2
    name = f"{PREFIX}-{secrets.token_hex(4)}"
    with McpGatewayClient(
        base_url=url,
        token=SecretStr(token),
        allow_insecure_http=os.environ.get("MCP_GATEWAY_ALLOW_INSECURE_HTTP", "").lower()
        in {"1", "true", "yes", "on"},
        allow_private_network=os.environ.get("MCP_GATEWAY_ALLOW_PRIVATE_NETWORK", "").lower()
        in {"1", "true", "yes", "on"},
    ) as client:
        workspace = client.workspaces.create(WorkspaceIn(name=name, description="EAB-80 seed"))
        payload = workspace.data
        workspace_id = payload.id if hasattr(payload, "id") else payload["id"]
        client.policies.create(
            PolicyIn(name=f"{name}-policy", workspace_id=workspace_id, description="EAB-80 seed")
        )
    print(f"seeded workspace: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
