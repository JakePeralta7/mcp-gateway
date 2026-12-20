"""The sync/async facades, resource wiring and secret-free reprs."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from mcp_gateway_client.client import AsyncMcpGatewayClient, McpGatewayClient
from mcp_gateway_client.errors import AuthenticationError, ConfigurationError
from mcp_gateway_client.plugins.base import Plugin
from mcp_gateway_client.plugins.builtin import RedactionPlugin
from mcp_gateway_client.testing import (
    AsyncFakeTransport,
    FakeTransport,
    make_problem,
    make_response,
)

TOKEN = "mcpapi_0123456789abcdef0123456789abcdef"


def _client(transport: FakeTransport) -> McpGatewayClient:
    return McpGatewayClient(
        "https://gateway.example",
        SecretStr(TOKEN),
        transport=transport,
        allow_private_network=True,
    )


def test_client_normalizes_the_base_url_and_exposes_resources() -> None:
    client = _client(FakeTransport())
    assert client.base_url == "https://gateway.example/api/v1"
    assert client.token_configured is True
    for name in (
        "admin_workspaces",
        "agents",
        "audit",
        "cache",
        "groups",
        "mcps",
        "me",
        "policies",
        "skills",
        "workspaces",
    ):
        assert getattr(client, name) is not None


def test_client_repr_never_contains_the_token() -> None:
    client = _client(FakeTransport())
    rendered = repr(client)
    assert TOKEN not in rendered
    assert "token_configured=True" in rendered


def test_execute_reaches_the_registry_and_transport() -> None:
    transport = FakeTransport([make_response(200, {"columns": []})])
    client = _client(transport)
    result = client.execute("getAdminAuditColumns")
    assert result.status == 200
    assert transport.requests[0].url == "https://gateway.example/api/v1/admin/audit/columns"


def test_resource_methods_delegate_to_the_executor() -> None:
    transport = FakeTransport([make_response(200, [])])
    client = _client(transport)
    result = client.groups.list()
    assert result.operation_id == "getAdminGroups"
    assert transport.requests[0].method == "GET"


def test_close_closes_the_transport() -> None:
    transport = FakeTransport()
    client = _client(transport)
    client.close()
    assert transport.closed is True


def test_context_manager_closes() -> None:
    transport = FakeTransport()
    with _client(transport) as client:
        assert client.token_configured is True
    assert transport.closed is True


def test_a_caller_redaction_plugin_is_merged_with_token_redaction() -> None:
    caller_secret = "caller-supplied-secret-value"
    transport = FakeTransport(
        [
            make_problem(
                401,
                code="authentication_failed",
                detail=f"{TOKEN} and {caller_secret} are both rejected",
            )
        ]
    )
    client = McpGatewayClient(
        "https://gateway.example",
        SecretStr(TOKEN),
        transport=transport,
        plugins=[RedactionPlugin(secrets=[caller_secret])],
        allow_private_network=True,
    )
    with pytest.raises(AuthenticationError) as caught:
        client.execute("getMe")
    rendered = str(caught.value)
    assert TOKEN not in rendered
    assert caller_secret not in rendered


def test_a_custom_plugin_may_not_take_over_redaction() -> None:
    class CustomRedaction(Plugin):
        id = "redaction"

    with pytest.raises(ConfigurationError, match="RedactionPlugin"):
        McpGatewayClient(
            "https://gateway.example",
            SecretStr(TOKEN),
            transport=FakeTransport(),
            plugins=[CustomRedaction()],
            allow_private_network=True,
        )


def test_token_must_be_a_secret_str() -> None:
    with pytest.raises(ConfigurationError, match="SecretStr"):
        McpGatewayClient("https://gateway.example", "plain")  # type: ignore[arg-type]


async def test_async_client_executes_and_closes() -> None:
    transport = AsyncFakeTransport([make_response(200, {"columns": []})])
    async with AsyncMcpGatewayClient(
        "https://gateway.example",
        SecretStr(TOKEN),
        transport=transport,
        allow_private_network=True,
    ) as client:
        assert TOKEN not in repr(client)
        result = await client.execute("getAdminAuditColumns")
        assert result.status == 200
    assert transport.closed is True
