"""Read-only enforcement at both seams, and confirm/destructive annotations."""

from __future__ import annotations

import inspect
import typing
from typing import Any

import pytest
from mcp_gateway_client import McpGatewayClient
from mcp_gateway_client.errors import PluginError
from mcp_gateway_client.testing import FakeTransport, make_response
from pydantic import BaseModel, RootModel, SecretStr

from gateway_admin_mcp import allowlist, runtime
from gateway_admin_mcp.plugins import consumer_plugins

from .fakes import FakeClient
from .test_allowlist import tool_functions


def _dummy_value(annotation: Any) -> Any:
    if annotation is int:
        return 1
    if annotation is str:
        return "x"
    if annotation is bool:
        return False
    if annotation is float:
        return 1.0
    if annotation is dict or typing.get_origin(annotation) is dict:
        return {}
    if typing.get_origin(annotation) is list:
        return []
    if inspect.isclass(annotation) and issubclass(annotation, RootModel):
        return annotation.model_construct(root=[])
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        return annotation.model_construct()
    return None


def _arguments(function: Any) -> dict[str, Any]:
    hints = typing.get_type_hints(function, include_extras=False)
    values: dict[str, Any] = {}
    for name, parameter in inspect.signature(function).parameters.items():
        if name == "confirm":
            values[name] = True
        elif parameter.default is inspect.Parameter.empty:
            values[name] = _dummy_value(hints.get(name))
    return values


@pytest.mark.parametrize("spec", allowlist.WRITE_SPECS, ids=lambda spec: spec.name)
def test_direct_write_helper_is_blocked_in_read_only_mode(spec: allowlist.ToolSpec) -> None:
    client = FakeClient()
    runtime.set_client(client)
    runtime.set_read_only(True)
    runtime.set_token_write_scope(True)
    function = tool_functions()[spec.name]
    with pytest.raises(runtime.GatewayAdminMcpError) as caught:
        function(**_arguments(function))
    assert caught.value.code == "READ_ONLY"
    assert client.calls == []


@pytest.mark.parametrize("spec", allowlist.WRITE_SPECS, ids=lambda spec: spec.name)
def test_direct_write_helper_is_blocked_without_declared_write_scope(
    spec: allowlist.ToolSpec,
) -> None:
    client = FakeClient()
    runtime.set_client(client)
    runtime.set_read_only(False)
    runtime.set_token_write_scope(False)
    function = tool_functions()[spec.name]
    with pytest.raises(runtime.GatewayAdminMcpError) as caught:
        function(**_arguments(function))
    assert caught.value.code == "READ_ONLY"
    assert client.calls == []


def _client(transport: FakeTransport) -> McpGatewayClient:
    return McpGatewayClient(
        base_url="https://gateway.invalid",
        token=SecretStr("mcpapi_fake-token"),
        transport=transport,
        plugins=consumer_plugins(),
        # Deterministic public resolution: no DNS and no private-network opt-in.
        resolver=lambda host: ("93.184.216.34",),
    )


def test_client_seam_blocks_a_write_even_when_the_helper_is_bypassed() -> None:
    runtime.set_read_only(True)
    transport = FakeTransport([])
    client = _client(transport)
    with pytest.raises(PluginError) as caught:
        client.execute("deleteAdminPoliciesByPolicyId", path_params={"policy_id": 1})
    assert runtime.error_code_for(caught.value) == "READ_ONLY"
    assert transport.requests == []


def test_client_seam_allows_a_write_when_both_switches_are_on() -> None:
    runtime.set_read_only(False)
    runtime.set_token_write_scope(True)
    transport = FakeTransport([make_response(204)])
    client = _client(transport)
    result = client.execute("deleteAdminPoliciesByPolicyId", path_params={"policy_id": 1})
    assert result.status == 204
    assert len(transport.requests) == 1


@pytest.mark.parametrize("spec", allowlist.WRITE_SPECS, ids=lambda spec: spec.name)
def test_every_write_tool_is_annotated(spec: allowlist.ToolSpec) -> None:
    assert spec.annotations.read_only_hint is False
    assert spec.annotations.destructive_hint is spec.destructive


@pytest.mark.parametrize("spec", allowlist.READ_SPECS, ids=lambda spec: spec.name)
def test_every_read_tool_is_annotated(spec: allowlist.ToolSpec) -> None:
    assert spec.annotations.read_only_hint is True
