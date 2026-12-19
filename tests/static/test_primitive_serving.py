"""Generic primitive-serving path characterization (OOP-15 F4).

The tools/resources/prompts triads are one descriptor-driven path: each
primitive carries its own list_changed notifier, modern subscription event
and legacy session send method, and one generic sender/registration
implementation serves all three. These tests pin that dispatch (legacy
send method, modern principal-tagged event, notifier targeting, the
resources-only subscription touch) and the typed `ResourcesWithHints`
return value of the gatekeeper.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.subscriptions import (
    PromptsListChanged,
    ResourcesListChanged,
    ToolsListChanged,
)

from mcp_gateway.proxy.gatekeeper import ResourcesWithHints
from mcp_gateway.proxy.gateway_server import GatewayServer
from mcp_gateway.proxy.list_changed import session_key
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.settings import ProxySettings

LEGACY = "2025-11-25"
MODERN = "2026-07-28"

_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="a", workspace_id=1)

_SERVINGS = [
    pytest.param("_tool_serving", "tools", ToolsListChanged, id="tools"),
    pytest.param("_resource_serving", "resources", ResourcesListChanged, id="resources"),
    pytest.param("_prompt_serving", "prompts", PromptsListChanged, id="prompts"),
]


class _FakeCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeFactory:
    def __call__(self) -> _FakeCtx:
        return _FakeCtx()


class _FakeManager:
    def connected_handles(self) -> list[Any]:
        return []


class _RecordingSession:
    """Session stand-in exposing every legacy list_changed send method."""

    def __init__(self, session_id: str = "s1") -> None:
        self._connection = SimpleNamespace(session_id=session_id)
        self.calls: list[str] = []

    async def send_tool_list_changed(self) -> None:
        self.calls.append("tools")

    async def send_resource_list_changed(self) -> None:
        self.calls.append("resources")

    async def send_prompt_list_changed(self) -> None:
        self.calls.append("prompts")


class _RecordingBus:
    def __init__(self) -> None:
        self.published: list[tuple[tuple[int, int | None], Any]] = []

    async def publish_for(self, principal_key: tuple[int, int | None], event: Any) -> None:
        self.published.append((principal_key, event))


def _ctx(session: Any, *, protocol_version: str = LEGACY) -> Any:
    return SimpleNamespace(session=session, protocol_version=protocol_version)


def _server() -> GatewayServer:
    return GatewayServer(
        _FakeManager(),  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=ProxySettings(),
        cursor_key=b"test-cursor-key",
    )


@pytest.mark.parametrize(("attr", "label", "event_cls"), _SERVINGS)
async def test_legacy_sender_invokes_only_matching_session_method(
    attr: str, label: str, event_cls: type[Any]
) -> None:
    server = _server()
    serving = getattr(server, attr)
    session = _RecordingSession()

    sender = server._sender_for(serving, _ctx(session), _PRINCIPAL)
    await sender()

    assert session.calls == [label]


@pytest.mark.parametrize(("attr", "label", "event_cls"), _SERVINGS)
async def test_modern_sender_publishes_matching_event_for_principal(
    attr: str, label: str, event_cls: type[Any]
) -> None:
    server = _server()
    bus = _RecordingBus()
    server._list_changed_bus = bus  # type: ignore[assignment]
    serving = getattr(server, attr)

    sender = server._sender_for(
        serving, _ctx(_RecordingSession(), protocol_version=MODERN), _PRINCIPAL
    )
    await sender()

    assert len(bus.published) == 1
    principal_key, event = bus.published[0]
    assert principal_key == (_PRINCIPAL.agent_id, _PRINCIPAL.workspace_id)
    assert isinstance(event, event_cls)


@pytest.mark.parametrize(("attr", "label", "event_cls"), _SERVINGS)
def test_registration_targets_only_matching_notifier(
    attr: str, label: str, event_cls: type[Any]
) -> None:
    server = _server()
    serving = getattr(server, attr)

    server._register_primitive_session(serving, _ctx(_RecordingSession()), _PRINCIPAL)

    for registered in server._primitive_servings:
        assert registered.notifier.session_count == (1 if registered is serving else 0)


def test_registration_without_session_is_best_effort_noop() -> None:
    server = _server()
    server._register_primitive_session(server._tool_serving, SimpleNamespace(), _PRINCIPAL)
    assert server._tool_serving.notifier.session_count == 0


def test_only_resource_registration_touches_subscription_session() -> None:
    server = _server()
    session = _RecordingSession()
    key = session_key(session)

    async def _sender() -> None:
        return None

    server._resource_subscriptions.acquire(
        key,
        _PRINCIPAL,
        _sender,
        namespaced_uri="gw.ws.mcp+file:///x",
        mcp_id=1,
        original_uri="file:///x",
    )
    entry = server._resource_subscriptions._sessions[key]

    entry.last_seen = 0.0
    server._register_primitive_session(server._tool_serving, _ctx(session), _PRINCIPAL)
    assert entry.last_seen == 0.0

    entry.last_seen = 0.0
    server._register_primitive_session(server._resource_serving, _ctx(session), _PRINCIPAL)
    assert entry.last_seen > 0.0


def test_resources_with_hints_is_frozen_dataclass() -> None:
    hints = ResourcesWithHints(
        resources=[],
        templates=[],
        resources_ttl_ms=0,
        resources_cache_scope="private",
        templates_ttl_ms=0,
        templates_cache_scope="private",
    )
    assert dataclasses.is_dataclass(hints)
    with pytest.raises(dataclasses.FrozenInstanceError):
        hints.resources_ttl_ms = 5  # type: ignore[misc]


async def test_list_resources_with_hints_none_principal_is_empty() -> None:
    server = _server()

    hints = await server.gatekeeper.list_resources_with_hints(None)

    assert isinstance(hints, ResourcesWithHints)
    assert hints.resources == []
    assert hints.templates == []
    assert (hints.resources_ttl_ms, hints.resources_cache_scope) == (0, "private")
    assert (hints.templates_ttl_ms, hints.templates_cache_scope) == (0, "private")
