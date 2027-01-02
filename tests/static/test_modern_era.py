"""Downstream era probing (spec 2026-07-28 readiness).

A combined raw JSON-RPC fake MCP (stdio subprocess, no Docker) speaks one of
two eras by argv: ``modern`` implements ONLY ``server/discover`` +
``tools/list``/``tools/call`` (``initialize``/``ping`` -> -32601) and refuses
modern calls that lack the per-request ``_meta`` protocol version;
``legacy`` implements ONLY the ``initialize`` handshake (``server/discover``
-> -32601). The gateway connection template must negotiate modern via
discover and fall back to legacy initialize on the same session. A raw
ASGI fake covers the HTTP transport (Mcp-Method/Mcp-Name/version headers,
no session, no GET-SSE), and the manager tests cover era storage on the
handle, re-probing across reconnects (era switch), and the modern watchdog
(discover re-probe instead of ping).
"""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import settings
from app.db.models import Mcp, Workspace
from app.mcps.connection import HttpMcpConnection, StdioMcpConnection
from app.mcps.handle import McpHandle
from app.mcps.manager import McpManager
from app.mcps.runtime import ContainerConfig, HttpTarget

MODERN = "2026-07-28"
META_KEY = "io.modelcontextprotocol/protocolVersion"

_FAKE_SCRIPT = textwrap.dedent(
    """
    import json
    import sys

    MODE = sys.argv[1]
    MODERN = "2026-07-28"
    META_KEY = "io.modelcontextprotocol/protocolVersion"
    TOOLS = [{
        "name": "echo",
        "description": "Echo text back",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }]


    def _result(id_, payload):
        return {"jsonrpc": "2.0", "id": id_, "result": payload}


    def _error(id_, code, message):
        return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        method = req.get("method", "")
        id_ = req.get("id")
        params = req.get("params") or {}
        if id_ is None:
            continue  # notification (e.g. notifications/initialized): ignore
        if MODE == "modern" and method == "server/discover":
            out = _result(id_, {
                "supportedVersions": [MODERN],
                "capabilities": {"tools": {}},
                "ttlMs": 0,
                "cacheScope": "private",
                "resultType": "complete",
            })
        elif MODE == "legacy" and method == "initialize":
            out = _result(id_, {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-legacy", "version": "1.0"},
            })
        elif method == "ping" and MODE == "legacy":
            out = _result(id_, {})
        elif method == "tools/list":
            payload = {"tools": TOOLS}
            if MODE == "modern":
                payload.update({"ttlMs": 0, "cacheScope": "private", "resultType": "complete"})
            out = _result(id_, payload)
        elif method == "tools/call":
            meta = params.get("_meta") or {}
            if MODE == "modern" and meta.get(META_KEY) != MODERN:
                out = _error(id_, -32602, "missing modern _meta protocolVersion")
            else:
                args = params.get("arguments") or {}
                payload = {"content": [{"type": "text", "text": args.get("text", "")}],
                           "isError": False}
                if MODE == "modern":
                    payload["resultType"] = "complete"
                out = _result(id_, payload)
        else:
            out = _error(id_, -32601, f"Method not found: {method}")
        try:
            sys.stdout.write(json.dumps(out) + "\\n")
            sys.stdout.flush()
        except BrokenPipeError:
            break
    """
)


def _fake_argv(tmp_path: Path, mode: str) -> list[str]:
    script = tmp_path / f"fake_mcp_{mode}.py"
    script.write_text(_FAKE_SCRIPT, encoding="utf-8")
    return [sys.executable, str(script), mode]


class _FakeRuntime:
    """Stdio launch stand-in: run_argv points at the fake MCP subprocess."""

    def __init__(self, argv: list[str]) -> None:
        self.argv = list(argv)
        self.removed: list[str] = []

    async def remove(self, name: str) -> None:
        self.removed.append(name)

    async def ensure_image(self, cfg: ContainerConfig) -> None:
        return None

    async def ensure_network(self, name: str) -> None:
        return None

    async def cleanup_env_files(self, paths: Any = None) -> None:
        return None

    async def preflight(self, cfg: ContainerConfig) -> None:
        return None

    async def start(self, cfg: ContainerConfig, name: str) -> list[Path]:
        return []

    async def published_port(self, name: str, port: int) -> int:
        return 49153

    def run_argv(self, cfg: ContainerConfig, name: str) -> list[str]:
        return list(self.argv)


def _stdio_config() -> ContainerConfig:
    return ContainerConfig(image="example/mcp")


async def _connect_stdio(runtime: _FakeRuntime):
    conn = StdioMcpConnection(runtime, _stdio_config(), "mcp-gw-ws-fake", skip_preflight=True)
    return conn.connect()


async def test_modern_fake_connect_list_call(tmp_path: Path) -> None:
    runtime = _FakeRuntime(_fake_argv(tmp_path, "modern"))
    async with await _connect_stdio(runtime) as result:
        # The fake rejects initialize with -32601, so a successful connect
        # can only have come from server/discover.
        assert result.era == "modern"
        assert result.protocol_version == MODERN
        assert result.session.protocol_version == MODERN
        assert [t.name for t in result.tools] == ["echo"]
        # The fake refuses tools/call without the modern _meta version stamp.
        call = await result.session.call_tool("echo", {"text": "hello-modern"})
        assert not call.is_error
        assert getattr(call.content[0], "text", None) == "hello-modern"


async def test_legacy_fake_falls_back_to_initialize(tmp_path: Path) -> None:
    runtime = _FakeRuntime(_fake_argv(tmp_path, "legacy"))
    async with await _connect_stdio(runtime) as result:
        # server/discover probe fails (-32601) and the same session falls
        # back to the legacy initialize handshake.
        assert result.era == "legacy"
        assert result.protocol_version == "2025-06-18"
        assert [t.name for t in result.tools] == ["echo"]
        call = await result.session.call_tool("echo", {"text": "hello-legacy"})
        assert not call.is_error
        assert getattr(call.content[0], "text", None) == "hello-legacy"


async def test_era_reprobed_on_every_connect(tmp_path: Path) -> None:
    """Reconnect cycles re-probe: a downstream that switched eras (image
    bumped :latest) is picked up by the next connect, both directions."""
    runtime = _FakeRuntime(_fake_argv(tmp_path, "legacy"))
    async with await _connect_stdio(runtime) as result:
        assert result.era == "legacy"
    runtime.argv = _fake_argv(tmp_path, "modern")
    async with await _connect_stdio(runtime) as result:
        assert result.era == "modern"
        assert result.protocol_version == MODERN
    runtime.argv = _fake_argv(tmp_path, "legacy")
    async with await _connect_stdio(runtime) as result:
        assert result.era == "legacy"


# -- HTTP modern fake (raw ASGI, stateless POST JSON-RPC) -------------------


class _ModernHttpFake:
    """Modern-only HTTP MCP: discover + tools/list/call, headers enforced.

    tools/call additionally requires the Mcp-Name header; GET (SSE) is 405.
    """

    def __init__(self) -> None:
        self.seen: list[tuple[str, str | None, str | None, str | None]] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        self.seen.append(
            (
                scope["method"],
                headers.get("mcp-method"),
                headers.get("mcp-name"),
                headers.get("mcp-protocol-version"),
            )
        )
        if scope["method"] == "GET":
            await send({"type": "http.response.start", "status": 405, "headers": []})
            await send({"type": "http.response.body", "body": b"no GET SSE in modern era"})
            return
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        req = json.loads(body or b"{}")
        method = req.get("method", "")
        params = req.get("params") or {}
        id_ = req.get("id")
        if id_ is None:
            await send({"type": "http.response.start", "status": 202, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return

        if method == "server/discover":
            if headers.get("mcp-method") != "server/discover" or (
                headers.get("mcp-protocol-version") != MODERN
            ):
                out = {"code": -32602, "message": "bad discover headers"}
                payload = {"jsonrpc": "2.0", "id": id_, "error": out}
            else:
                payload = {
                    "jsonrpc": "2.0",
                    "id": id_,
                    "result": {
                        "supportedVersions": [MODERN],
                        "capabilities": {"tools": {}},
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "resultType": "complete",
                    },
                }
        elif method == "tools/list":
            meta = params.get("_meta") or {}
            if headers.get("mcp-protocol-version") != MODERN or meta.get(META_KEY) != MODERN:
                payload = {
                    "jsonrpc": "2.0",
                    "id": id_,
                    "error": {"code": -32602, "message": "missing modern version stamp"},
                }
            else:
                payload = {
                    "jsonrpc": "2.0",
                    "id": id_,
                    "result": {
                        "tools": [
                            {
                                "name": "echo",
                                "description": "Echo",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"text": {"type": "string"}},
                                    "required": ["text"],
                                },
                            }
                        ],
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "resultType": "complete",
                    },
                }
        elif method == "tools/call":
            if headers.get("mcp-name") != "echo":
                payload = {
                    "jsonrpc": "2.0",
                    "id": id_,
                    "error": {"code": -32602, "message": "bad or missing Mcp-Name header"},
                }
            else:
                args = params.get("arguments") or {}
                payload = {
                    "jsonrpc": "2.0",
                    "id": id_,
                    "result": {
                        "content": [{"type": "text", "text": args.get("text", "")}],
                        "isError": False,
                        "resultType": "complete",
                    },
                }
        else:
            payload = {
                "jsonrpc": "2.0",
                "id": id_,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        data = json.dumps(payload).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [[b"content-type", b"application/json"]],
            }
        )
        await send({"type": "http.response.body", "body": data})


async def test_modern_http_connect_list_call(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _ModernHttpFake()
    runtime = _FakeRuntime([])
    cfg = ContainerConfig(
        image="example/mcp",
        http=HttpTarget(container_port=8045, path="/mcp", publish=True),
        network="none",
    )
    conn = HttpMcpConnection(
        runtime, cfg, "mcp-gw-ws-httpfake", skip_preflight=True, in_container=False
    )

    async def _ready(self: HttpMcpConnection, endpoint: str) -> None:
        return None

    def _client(
        self: HttpMcpConnection, cfg: ContainerConfig, endpoint: str = ""
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake), base_url="http://127.0.0.1:49153"
        )

    monkeypatch.setattr(HttpMcpConnection, "_wait_for_endpoint", _ready)
    monkeypatch.setattr(HttpMcpConnection, "_http_client", _client)
    monkeypatch.setattr("app.mcps.connection.runs_in_container", lambda: False)

    async with conn.connect() as result:
        assert result.era == "modern"
        assert result.protocol_version == MODERN
        assert [t.name for t in result.tools] == ["echo"]
        call = await result.session.call_tool("echo", {"text": "hello-http"})
        assert not call.is_error
        assert getattr(call.content[0], "text", None) == "hello-http"

    assert ("POST", "server/discover", None, MODERN) in fake.seen
    assert ("POST", "tools/list", None, MODERN) in fake.seen
    assert ("POST", "tools/call", "echo", MODERN) in fake.seen


# -- manager level: era on handle, watchdog ---------------------------------


def _model() -> Mcp:
    ws = Workspace(id=1, name="ws", slug="ws")
    return Mcp(
        id=1,
        workspace_id=1,
        workspace=ws,
        name="fake",
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=False,
        data_path=None,
        enabled=True,
    )


async def _connect_until_connected(manager: McpManager, handle: McpHandle) -> asyncio.Task[None]:
    """Start one production-shaped connect attempt and wait until it is live.

    Goes through ``manager._connect`` rather than driving
    ``manager._lifecycle.run_connection`` directly: ``_connect`` installs a
    fresh ``_stop`` event (and resets the connecting state) for every
    attempt, which is the invariant a reused
    handle needs. Without it a second ``_run`` on the same handle sees the
    previous cycle's already-set ``_stop`` and stops right after connecting.
    """
    from app.mcps.handle import McpStatus

    connected = asyncio.Event()
    original_transition = handle.transition

    def observe(state: McpStatus, **kwargs: Any) -> None:
        original_transition(state, **kwargs)
        if state is McpStatus.CONNECTED:
            connected.set()

    handle.transition = observe  # type: ignore[method-assign]
    await manager._connect(handle)
    await asyncio.wait_for(connected.wait(), timeout=10)
    assert handle.status == "connected"
    assert handle._task is not None
    handle.transition = original_transition  # type: ignore[method-assign]
    return handle._task


async def _run_until_stopped(manager: McpManager, handle: McpHandle) -> None:
    task = await _connect_until_connected(manager, handle)
    handle._stop.set()
    await asyncio.wait_for(task, timeout=10)


async def test_manager_stores_era_and_reprobes_on_reconnect(tmp_path: Path) -> None:
    """Manager-session level (subprocess fake, no Docker/DB): the negotiated
    era lands on the handle, and an era switch across reconnects overrides
    the cached era in both directions."""
    mcp = _model()
    runtime = _FakeRuntime(_fake_argv(tmp_path, "legacy"))
    manager = McpManager(runtime=runtime)  # type: ignore[arg-type]
    _, _, _, volume = manager._names(mcp)
    handle = McpHandle(
        mcp=mcp,
        slug="fake",
        ws_slug="ws",
        container_name="mcp-gw-ws-fake",
        volume_name=volume,
        desired_key=manager._desired_key(mcp),
    )
    manager._handles[mcp.id] = handle

    await _run_until_stopped(manager, handle)
    assert handle.era == "legacy"
    assert handle.protocol_version == "2025-06-18"

    runtime.argv = _fake_argv(tmp_path, "modern")
    task = await _connect_until_connected(manager, handle)
    assert handle.era == "modern"
    assert handle.protocol_version == MODERN
    call = await manager.call_tool(handle, "echo", {"text": "via-manager"})
    assert not call.is_error
    assert getattr(call.content[0], "text", None) == "via-manager"
    handle._stop.set()
    await asyncio.wait_for(task, timeout=10)


async def test_manager_stores_downstream_list_cache_hints(tmp_path: Path) -> None:
    """Modern downstream list-result ttlMs/cacheScope land on the handle;
    a legacy downstream (which declares none on the wire) leaves None."""
    mcp = _model()
    runtime = _FakeRuntime(_fake_argv(tmp_path, "legacy"))
    manager = McpManager(runtime=runtime)  # type: ignore[arg-type]
    _, _, _, volume = manager._names(mcp)
    handle = McpHandle(
        mcp=mcp,
        slug="fake",
        ws_slug="ws",
        container_name="mcp-gw-ws-fake",
        volume_name=volume,
        desired_key=manager._desired_key(mcp),
    )
    manager._handles[mcp.id] = handle

    await _run_until_stopped(manager, handle)
    assert handle.era == "legacy"
    assert handle.list_ttl_ms is None
    assert handle.list_cache_scope is None

    runtime.argv = _fake_argv(tmp_path, "modern")
    task = await _connect_until_connected(manager, handle)
    assert handle.era == "modern"
    # The modern fake answers tools/list with ttlMs 0 / cacheScope private.
    assert handle.list_ttl_ms == 0
    assert handle.list_cache_scope == "private"
    handle._stop.set()
    await asyncio.wait_for(task, timeout=10)


class _ProbeSession:
    """Watchdog stand-in recording which liveness probe the manager issues."""

    def __init__(self, *, fail: bool) -> None:
        self.protocol_version: str | None = MODERN
        self._fail = fail
        self.discover_calls: list[str] = []
        self.requests: list[Any] = []
        self.discover_event = asyncio.Event()

    async def send_discover(self, version: str) -> dict[str, Any]:
        self.discover_calls.append(version)
        self.discover_event.set()
        if self._fail:
            raise RuntimeError("connection lost")
        return {"supportedVersions": [MODERN]}

    async def send_request(self, req: Any, result_type: Any, **kwargs: Any) -> Any:
        self.requests.append(req)
        if self._fail:
            raise RuntimeError("connection lost")
        return result_type()


def _watch_handle(manager: McpManager, era: str) -> McpHandle:
    mcp = _model()
    return McpHandle(
        mcp=mcp,
        slug="fake",
        ws_slug="ws",
        container_name="",
        desired_key=manager._desired_key(mcp),
        era=era,
        session=None,
    )


async def test_watchdog_modern_uses_discover_not_ping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Modern watchdog probes with server/discover, not ping; fails on legacy probe drift."""
    from mcp.types import PingRequest

    monkeypatch.setattr(settings, "mcp_heartbeat_interval_seconds", 0.01)
    manager = McpManager(runtime=_FakeRuntime([]))  # type: ignore[arg-type]
    handle = _watch_handle(manager, "modern")

    failing = _ProbeSession(fail=True)
    await asyncio.wait_for(manager._lifecycle.watch_connection(handle, failing), timeout=5)  # type: ignore[arg-type]
    assert failing.discover_calls == [MODERN]
    assert failing.requests == []

    healthy = _ProbeSession(fail=False)
    task = asyncio.create_task(manager._lifecycle.watch_connection(handle, healthy))  # type: ignore[arg-type]
    await asyncio.wait_for(healthy.discover_event.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert healthy.discover_calls
    assert all(not isinstance(r, PingRequest) for r in healthy.requests)


async def test_watchdog_legacy_still_pings(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.types import PingRequest

    monkeypatch.setattr(settings, "mcp_heartbeat_interval_seconds", 0.01)
    manager = McpManager(runtime=_FakeRuntime([]))  # type: ignore[arg-type]
    handle = _watch_handle(manager, "legacy")
    session = _ProbeSession(fail=True)
    await asyncio.wait_for(manager._lifecycle.watch_connection(handle, session), timeout=5)  # type: ignore[arg-type]
    assert session.discover_calls == []
    assert len(session.requests) == 1
    assert isinstance(session.requests[0], PingRequest)


# -- agent side: FastMCP http_app + swapped server (probe regression) -------


async def test_agent_side_answers_server_discover() -> None:
    """The gateway-shaped agent server (FastMCP http_app with the low-level
    Server swapped in, mirroring main.py) answers a modern SDK client's
    server/discover and tools/list. Probe-only per task brief: this pins
    the observed FastMCP 4.2.9/mcp 2.3.0 behaviour so a future SDK bump
    that drops modern serving fails loudly instead of silently."""
    from fastmcp import FastMCP
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.lowlevel.server import Server

    async def on_list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="probe__fake__echo",
                    description="Echo",
                    input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
                )
            ]
        )

    low = Server(
        "gateway-probe",
        version="0.1.0",
        on_list_tools=on_list_tools,
        on_call_tool=None,
    )
    fastmcp_server = FastMCP("mcp-gateway", version="0.1.0")
    fastmcp_server._mcp_server = low  # mirror main.py swap
    app = fastmcp_server.http_app(
        path="/{agent_guid}", transport="streamable-http", stateless_http=True
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
            async with streamable_http_client("http://agent/probe-guid", http_client=client) as (
                read,
                write,
            ):
                async with ClientSession(read, write) as session:
                    discovered = await session.discover()
                    assert discovered.supported_versions == [MODERN]
                    tools = await session.list_tools()
                    assert [t.name for t in tools.tools] == ["probe__fake__echo"]
