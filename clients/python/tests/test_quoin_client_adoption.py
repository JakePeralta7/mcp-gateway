"""Adoption contract for shared ``quoin-client`` runtime.

The client keeps its host-owned models, operations, resources, facade, error
taxonomy/messages, codegen/contract/wheel scripts and CLI. Generic transport,
retry constants, redaction primitives and testing doubles come from the
exact-pinned quoin-client package.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SRC = PROJECT / "src" / "mcp_gateway_client"


def _load_project() -> dict:
    return tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))


def test_quoin_client_runtime_pin_and_pypi_lock() -> None:
    project = _load_project()
    deps = project["project"]["dependencies"]
    quoin = [d for d in deps if d.lower().replace("_", "-").startswith("quoin-client")]
    assert quoin == ["quoin-client==0.1.0"]

    lock = tomllib.loads((PROJECT / "uv.lock").read_text(encoding="utf-8"))
    packages = [e for e in lock["package"] if e["name"] == "quoin-client"]
    assert len(packages) == 1
    pkg = packages[0]
    assert pkg["version"] == "0.1.0"
    assert pkg["source"] == {"registry": "https://pypi.org/simple"}
    assert not any(
        key in pkg for key in ("directory", "editable", "path", "git", "subdirectory")
    ), pkg.get("source")
    assert pkg["wheels"], "uv.lock carries no hashed wheel for quoin-client"


def test_runtime_modules_delegate_to_quoin_client() -> None:
    transport = (SRC / "transport.py").read_text(encoding="utf-8")
    assert "from quoin_client.transport import" in transport
    assert "from quoin_client.errors import" in transport

    retry = (SRC / "retry.py").read_text(encoding="utf-8")
    assert "from quoin_client.retry import" in retry

    testing = (SRC / "testing.py").read_text(encoding="utf-8")
    assert "from quoin_client.testing import" in testing

    redaction = (SRC / "plugins" / "builtin" / "redaction.py").read_text(encoding="utf-8")
    assert "from quoin_client.redaction import" in redaction

    # No direct httpx transport implementation left in the host module.
    assert "httpx.Client(" not in transport
    assert "httpx.AsyncClient(" not in transport


def test_quoin_client_not_a_dev_only_dependency() -> None:
    project = _load_project()
    dev = project.get("dependency-groups", {}).get("dev", [])
    assert not any(d.lower().replace("_", "-").startswith("quoin-client==") for d in dev)


def test_transport_maps_quoin_oversized_response_to_non_retryable_protocol_error() -> None:
    import asyncio

    import pytest
    import quoin_client.transport as qt
    from quoin_client.errors import ConfigurationError as QuoinConfigurationError
    from quoin_client.errors import ResponseTooLargeError as QuoinResponseTooLargeError

    from mcp_gateway_client.errors import ConfigurationError, ProtocolError
    from mcp_gateway_client.transport import (
        HttpxAsyncTransport,
        HttpxSyncTransport,
        PreparedRequest,
        Timeout,
    )

    request = PreparedRequest(
        method="GET",
        url="https://gateway.example.com/api/v1/workspaces",
        headers={},
        content=None,
        timeout=Timeout(),
    )
    sync = HttpxSyncTransport()
    async_transport = HttpxAsyncTransport()
    orig_s = qt.HttpxSyncTransport.send
    orig_a = qt.HttpxAsyncTransport.send
    try:

        def raise_oversized(self, request):  # type: ignore[no-untyped-def]
            raise QuoinResponseTooLargeError("too large")

        async def araise_oversized(self, request):  # type: ignore[no-untyped-def]
            raise QuoinResponseTooLargeError("too large")

        qt.HttpxSyncTransport.send = raise_oversized  # type: ignore[assignment]
        qt.HttpxAsyncTransport.send = araise_oversized  # type: ignore[assignment]
        with pytest.raises(ProtocolError) as sync_exc:
            sync.send(request)
        assert sync_exc.value.retryable is False
        with pytest.raises(ProtocolError) as async_exc:
            asyncio.run(async_transport.send(request))
        assert async_exc.value.retryable is False

        def raise_config(self, request):  # type: ignore[no-untyped-def]
            raise QuoinConfigurationError("bad config")

        async def araise_config(self, request):  # type: ignore[no-untyped-def]
            raise QuoinConfigurationError("bad config")

        qt.HttpxSyncTransport.send = raise_config  # type: ignore[assignment]
        qt.HttpxAsyncTransport.send = araise_config  # type: ignore[assignment]
        with pytest.raises(ConfigurationError):
            sync.send(request)
        with pytest.raises(ConfigurationError):
            asyncio.run(async_transport.send(request))
    finally:
        qt.HttpxSyncTransport.send = orig_s  # type: ignore[assignment]
        qt.HttpxAsyncTransport.send = orig_a  # type: ignore[assignment]
        sync.close()
        asyncio.run(async_transport.aclose())


def test_executor_does_not_retry_or_wrap_typed_transport_errors() -> None:
    import pytest

    from mcp_gateway_client.errors import ConfigurationError, ProtocolError
    from mcp_gateway_client.executor import AsyncExecutor, SyncExecutor
    from mcp_gateway_client.operations import default_registry
    from mcp_gateway_client.plugins.base import PluginChain
    from mcp_gateway_client.testing import AsyncFakeTransport, FakeTransport

    registry = default_registry()

    class _FailingSync(FakeTransport):
        def send(self, request):  # type: ignore[no-untyped-def]
            self.requests.append(request)
            raise ProtocolError("response too large", retryable=False)

    class _FailingAsync(AsyncFakeTransport):
        async def send(self, request):  # type: ignore[no-untyped-def]
            self.requests.append(request)
            raise ProtocolError("response too large", retryable=False)

    sync_transport = _FailingSync()
    sync_exec = SyncExecutor(
        sync_transport,
        registry=registry,
        base_url="https://gateway.example.com/api/v1",
        chain=PluginChain([]),
    )
    with pytest.raises(ProtocolError) as exc:
        sync_exec.execute("getMe")
    assert exc.value.retryable is False
    assert exc.value.message == "response too large"
    assert len(sync_transport.requests) == 1

    async_transport = _FailingAsync()
    async_exec = AsyncExecutor(
        async_transport,
        registry=registry,
        base_url="https://gateway.example.com/api/v1",
        chain=PluginChain([]),
    )
    import asyncio

    with pytest.raises(ProtocolError) as aexc:
        asyncio.run(async_exec.execute("getMe"))
    assert aexc.value.retryable is False
    assert len(async_transport.requests) == 1

    class _ConfigSync(FakeTransport):
        def send(self, request):  # type: ignore[no-untyped-def]
            self.requests.append(request)
            raise ConfigurationError("bad")

    config_exec = SyncExecutor(
        _ConfigSync(),
        registry=registry,
        base_url="https://gateway.example.com/api/v1",
        chain=PluginChain([]),
    )
    with pytest.raises(ConfigurationError):
        config_exec.execute("getMe")
