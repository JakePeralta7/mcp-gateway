"""Auth/transport registry extensibility proofs (Task 3).

A third auth strategy and a third transport are registered here, in test
code only, with no core edits: the factories must resolve both purely
through ``AUTH_STRATEGIES`` / ``TRANSPORT_ADAPTERS``.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.auth import registry as auth_registry
from app.auth.registry import UnknownAuthStrategyError
from app.mcps.connection import (
    HttpMcpConnection,
    McpConnection,
    StdioMcpConnection,
    make_http_connection,
)
from app.mcps.manager import McpManager
from app.mcps.runtime import registry as runtime_registry
from app.mcps.runtime.base import ContainerConfig, HttpTarget
from app.mcps.runtime.docker import DockerContainerRuntime
from app.mcps.runtime.registry import (
    TransportBuildContext,
    UnknownTransportAdapterError,
)
from app.proxy.auth_strategies import (
    ApiKeyStrategy,
    AuthStrategyFactory,
    OidcStrategy,
)

_SRC = Path(__file__).resolve().parents[2] / "app"


class _FakeAuthStrategy:
    async def authenticate(self, agent: Any, token: str) -> bool:
        return token == "sekret"


class _FakeConnection(McpConnection):
    @asynccontextmanager
    async def _open_transport(self):  # type: ignore[override]
        yield None, None


def _manager() -> McpManager:
    return McpManager(runtime=DockerContainerRuntime())


def _stdio_config() -> ContainerConfig:
    return ContainerConfig(image="example/mcp")


def _http_config() -> ContainerConfig:
    return ContainerConfig(
        image="example/mcp",
        http=HttpTarget(container_port=8045, path="/mcp", publish=True),
    )


# -- auth -------------------------------------------------------------------


def test_builtin_auth_strategies_resolve_unchanged() -> None:
    factory = AuthStrategyFactory(None, object())  # type: ignore[arg-type]
    assert isinstance(factory.get_strategy("api_key"), ApiKeyStrategy)
    assert isinstance(factory.get_strategy("oidc"), OidcStrategy)
    assert isinstance(factory.get_strategy("oauth2"), OidcStrategy)
    assert factory.get_strategy("API_KEY") is factory.get_strategy("api_key")


def test_fake_third_auth_strategy_needs_no_core_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        auth_registry.AUTH_STRATEGIES,
        "fake_third",
        lambda context: _FakeAuthStrategy(),
    )
    factory = AuthStrategyFactory(None, object())  # type: ignore[arg-type]
    strategy = factory.get_strategy("fake_third")
    assert isinstance(strategy, _FakeAuthStrategy)


async def test_fake_third_auth_strategy_authenticates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        auth_registry.AUTH_STRATEGIES,
        "fake_third",
        lambda context: _FakeAuthStrategy(),
    )
    factory = AuthStrategyFactory(None, object())  # type: ignore[arg-type]
    assert await factory.get_strategy("fake_third").authenticate(object(), "sekret")  # type: ignore[arg-type]
    assert not await factory.get_strategy("fake_third").authenticate(object(), "nope")  # type: ignore[arg-type]


def test_unknown_auth_type_lists_registered_strategies() -> None:
    factory = AuthStrategyFactory(None, object())  # type: ignore[arg-type]
    with pytest.raises(
        UnknownAuthStrategyError, match="Registered auth strategies: api_key, oauth2, oidc"
    ):
        factory.get_strategy("smoke-signals")


def test_auth_factory_boot_fails_when_persisted_type_unregistered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(auth_registry.AUTH_STRATEGIES, "oidc")
    with pytest.raises(RuntimeError, match="no auth strategy registered for: oidc"):
        AuthStrategyFactory(None, object())  # type: ignore[arg-type]


def test_auth_factory_has_no_concrete_class_branch() -> None:
    source = (_SRC / "proxy" / "auth_strategies.py").read_text(encoding="utf-8")
    assert "if cls is" not in source
    assert "is OidcStrategy" not in source
    assert "is ApiKeyStrategy" not in source


# -- transport ---------------------------------------------------------------


def test_builtin_transports_resolve_unchanged() -> None:
    manager = _manager()
    stdio = manager._create_connection(
        SimpleNamespace(transport="stdio"), _stdio_config(), "mcp-a", "ws"
    )
    assert isinstance(stdio, StdioMcpConnection)
    assert stdio.skip_preflight is True
    http = manager._create_connection(
        SimpleNamespace(transport="http"), _http_config(), "mcp-b", "ws"
    )
    assert isinstance(http, HttpMcpConnection)
    assert http.skip_preflight is True


def test_fake_transport_needs_no_core_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_factory(ctx: TransportBuildContext) -> McpConnection:
        seen["ctx"] = ctx
        return _FakeConnection(
            ctx.runtime, ctx.cfg, ctx.name, ctx.ws_slug, skip_preflight=ctx.skip_preflight
        )

    monkeypatch.setitem(
        runtime_registry.TRANSPORT_ADAPTERS,
        "fake",
        runtime_registry.TransportSpec(name="fake", adapter=fake_factory),
    )
    manager = _manager()
    conn = manager._create_connection(
        SimpleNamespace(transport="fake"), _stdio_config(), "mcp-a", "ws"
    )
    assert isinstance(conn, _FakeConnection)
    ctx = seen["ctx"]
    assert isinstance(ctx, TransportBuildContext)
    assert ctx.skip_preflight is True
    assert ctx.address_mode in ("auto", "network", "published")
    assert isinstance(ctx.in_container, bool)


def test_unknown_transport_lists_registered_transports() -> None:
    manager = _manager()
    mcp = SimpleNamespace(transport="smoke-signals")
    with pytest.raises(UnknownTransportAdapterError, match="Registered transports: http, stdio"):
        manager._validate_transport(mcp, _stdio_config())  # type: ignore[arg-type]
    with pytest.raises(UnknownTransportAdapterError, match="Registered transports: http, stdio"):
        manager._create_connection(mcp, _stdio_config(), "mcp-a", "ws")  # type: ignore[arg-type]


def test_manager_boot_fails_on_broken_transport_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        runtime_registry.TRANSPORT_ADAPTERS,
        "broken",
        runtime_registry.TransportSpec(name="broken", adapter="app.mcps.connection.NoSuchFactory"),
    )
    with pytest.raises(RuntimeError, match="transport adapter 'broken' failed to resolve"):
        _manager()


def test_http_without_target_fails_fast_via_manager() -> None:
    # Regression: an http spec with no HTTP target must be rejected at
    # construction (before any image ensure/run), with the specific
    # pre-launch message, not after _ensure_image inside connect().
    manager = _manager()
    with pytest.raises(
        ValueError, match="declares transport 'http' but its launch spec has no HTTP target"
    ):
        manager._create_connection(
            SimpleNamespace(transport="http"),
            _stdio_config(),
            "mcp-a",
            "ws",  # type: ignore[arg-type]
        )


def test_http_without_target_fails_fast_in_factory() -> None:
    with pytest.raises(
        ValueError, match="declares transport 'http' but its launch spec has no HTTP target"
    ):
        make_http_connection(
            TransportBuildContext(
                runtime=DockerContainerRuntime(),
                cfg=_stdio_config(),
                name="mcp-a",
            )
        )


def test_manager_has_no_transport_branch() -> None:
    source = (_SRC / "mcps" / "manager.py").read_text(encoding="utf-8")
    assert "_is_http" not in source
    assert 'transport == "http"' not in source
    assert "HttpMcpConnection(" not in source
    assert "StdioMcpConnection(" not in source
