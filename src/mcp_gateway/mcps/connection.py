"""MCP connection template - Template Method pattern for the connection lifecycle.

The template fixes the order of a connection attempt:

    preflight -> ensure image -> open transport -> initialize session -> list tools

Subclasses only implement the transport-specific :meth:`_open_transport` step.
``connect()`` is an async context manager because an MCP connection is
long-lived: the transport and the ``ClientSession`` must stay open while the
session is in use. Entering and exiting every context manager inside one
``async with`` keeps them in the same task, which anyio (the MCP SDK's async
backbone) requires.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Tool

from mcp_gateway.config import settings
from mcp_gateway.mcps.diagnostics import (
    McpDiagnostic,
    preflight_container,
    resolve_env,
    resolve_headers,
)
from mcp_gateway.mcps.env_scrub import scrub_gateway_env
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerStartFailed,
    McpEndpointNotReady,
    runs_in_container,
)
from mcp_gateway.mcps.runtime.docker import DockerContainerRuntime
from mcp_gateway.metrics import record_mcp_phase

_BUILTIN_NETWORKS = ("none", "bridge", "host")
_ADDRESS_MODES = ("auto", "network", "published")


async def resolve_http_endpoint(
    runtime: DockerContainerRuntime,
    cfg: ContainerConfig,
    name: str,
    *,
    address_mode: str | None = None,
    in_container: bool | None = None,
) -> str:
    """Resolve the Streamable HTTP URL the gateway dials for a container.

    ``network`` addresses the container by name on the shared Docker network
    and only works when the gateway is containerized too. ``published`` uses the
    ephemeral host port docker bound on 127.0.0.1, which is what a gateway
    running on the host (e.g. Windows with a named-pipe socket) needs.

    ``address_mode``/``in_container`` let the caller override the process-wide
    settings (the manager caches and can monkeypatch the latter).
    """
    http = cfg.http
    if http is None:
        raise ValueError("resolve_endpoint requires cfg.http")

    mode = (address_mode or settings.mcp_http_address_mode or "auto").strip().lower()
    if mode not in _ADDRESS_MODES:
        mode = "auto"
    if mode == "auto":
        containerized = runs_in_container() if in_container is None else in_container
        mode = "network" if containerized else "published"

    if mode == "network" or not http.publish:
        return f"http://{name}:{http.container_port}{http.path}"

    port = await runtime.published_port(name, http.container_port)
    if port is None:
        raise ContainerStartFailed(
            f"container {name} did not publish port {http.container_port}"
        )
    return f"http://127.0.0.1:{port}{http.path}"


@dataclass
class ConnectionResult:
    """Result of a successful MCP connection."""

    tools: list[Tool]
    diagnostic: McpDiagnostic
    session: ClientSession
    read_stream: Any
    write_stream: Any


class McpConnectionFailed(Exception):
    """Raised when a connection attempt fails during template execution."""

    def __init__(self, diagnostic: McpDiagnostic) -> None:
        self.diagnostic = diagnostic
        super().__init__(diagnostic.message)


class McpConnection(ABC):
    """Template for the MCP connection lifecycle.

    Subclasses implement the transport-specific :meth:`_open_transport` step.
    """

    def __init__(
        self,
        runtime: DockerContainerRuntime,
        cfg: ContainerConfig,
        name: str,
        ws_slug: str = "",
        *,
        ca_bundle_path: str | None = None,
    ) -> None:
        self.runtime = runtime
        self.cfg = cfg
        self.name = name
        self.ws_slug = ws_slug
        self.ca_bundle_path = ca_bundle_path

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[ConnectionResult]:
        """Run the template and yield the connected session.

        The transport and session stay open for the duration of the ``async
        with`` block and are torn down on exit.
        """
        await self._preflight()
        await self._ensure_image()
        self._validate_transport()
        async with self._open_transport() as (read, write):
            async with ClientSession(read, write) as session:
                # Phase: initialize
                with self._timed_phase("initialize"):
                    await session.initialize()

                # Phase: list_tools
                with self._timed_phase("list_tools"):
                    tools = list((await session.list_tools()).tools)

                yield ConnectionResult(
                    tools=tools,
                    diagnostic=self._success_diagnostic(),
                    session=session,
                    read_stream=read,
                    write_stream=write,
                )

    # --- Override points -------------------------------------------------

    @contextmanager
    def _timed_phase(self, phase: str) -> Iterator[None]:
        """Record the duration and outcome of a single connection phase."""
        start = time.time()
        try:
            yield
        except BaseException:
            record_mcp_phase(
                workspace=self.ws_slug,
                mcp=self.name,
                phase=phase,
                status="error",
                duration=time.time() - start,
            )
            raise
        else:
            record_mcp_phase(
                workspace=self.ws_slug,
                mcp=self.name,
                phase=phase,
                status="ok",
                duration=time.time() - start,
            )

    async def _preflight(self) -> None:
        """Runtime and container preflight checks."""
        with self._timed_phase("preflight"):
            diag = await self.runtime.preflight(self.cfg)
            if diag is not None:
                raise McpConnectionFailed(diag)
            result = preflight_container(self.cfg)
            if not result.ok:
                raise McpConnectionFailed(result.diagnostic)

    async def _ensure_image(self) -> None:
        """Ensure the container image is available."""
        with self._timed_phase("image_pull"):
            await self.runtime.ensure_image(self.cfg)

    def _validate_transport(self) -> None:  # noqa: B027 - optional hook, no-op default
        """Validate transport configuration. No-op by default."""

    @abstractmethod
    def _open_transport(self) -> Any:
        """Return an async context manager yielding ``(read, write)`` streams."""
        ...

    def _success_diagnostic(self) -> McpDiagnostic:
        return McpDiagnostic(
            code="connected",
            message="MCP connected successfully.",
            phase="connected",
            status="ok",
            executable=self.cfg.image_ref(),
            container={"image": self.cfg.image_ref()},
        )


class StdioMcpConnection(McpConnection):
    """MCP connection over stdio transport (``docker run -i`` as the child)."""

    @asynccontextmanager
    async def _open_transport(self) -> AsyncIterator[tuple[Any, Any]]:
        async with AsyncExitStack() as stack:
            with self._timed_phase("run"):
                await self.runtime.remove(self.name)
                argv = self.runtime.run_argv(self.cfg, self.name)
                params = StdioServerParameters(
                    command=argv[0],
                    args=argv[1:] if len(argv) > 1 else [],
                    env={**scrub_gateway_env(), **resolve_env(self.cfg.env)},
                )
                streams = await stack.enter_async_context(stdio_client(params))
                # docker only reads the env file while creating the container, so
                # it can be cleaned up as soon as the child has started.
                await self.runtime.cleanup_env_files()
            yield streams[0], streams[1]


class HttpMcpConnection(McpConnection):
    """MCP connection over Streamable HTTP transport."""

    def _validate_transport(self) -> None:
        if self.cfg.http is None:
            raise ValueError("HTTP config required for http transport")

    @asynccontextmanager
    async def _open_transport(self) -> AsyncIterator[tuple[Any, Any]]:
        cfg = self.cfg
        async with AsyncExitStack() as stack:
            with self._timed_phase("run"):
                if cfg.network not in _BUILTIN_NETWORKS:
                    await self.runtime.ensure_network(cfg.network)
                # A host gateway cannot resolve container names, so dial a published
                # loopback port; a containerized gateway talks over the network.
                if not runs_in_container() and cfg.http is not None and not cfg.http.publish:
                    cfg = cfg.model_copy(
                        update={"http": cfg.http.model_copy(update={"publish": True})}
                    )
                await self.runtime.start(cfg, self.name)
                await self.runtime.cleanup_env_files()
                endpoint = await self._resolve_endpoint(cfg)
                await self._wait_for_endpoint(endpoint)
            client = await stack.enter_async_context(self._http_client(cfg))
            streams = await stack.enter_async_context(
                streamable_http_client(endpoint, http_client=client)
            )
            yield streams[0], streams[1]

    async def _resolve_endpoint(self, cfg: ContainerConfig) -> str:
        return await resolve_http_endpoint(self.runtime, cfg, self.name)

    def _http_client(self, cfg: ContainerConfig) -> httpx.AsyncClient:
        http = cfg.http
        headers = resolve_headers(http.headers if http else None, resolve_env(cfg.env))
        verify: str | bool = True
        if self.ca_bundle_path and Path(self.ca_bundle_path).is_file():
            verify = self.ca_bundle_path
        return httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(
                settings.mcp_http_request_timeout_seconds,
                read=settings.mcp_http_sse_read_timeout_seconds,
            ),
            headers=headers or None,
            verify=verify,
        )

    async def _wait_for_endpoint(self, endpoint: str) -> None:
        parts = urlsplit(endpoint)
        host = parts.hostname
        if not host:
            raise McpEndpointNotReady(f"cannot parse MCP endpoint {endpoint!r}")
        port = parts.port or (443 if parts.scheme == "https" else 80)

        timeout = settings.mcp_http_connect_timeout_seconds
        interval = max(0.05, settings.mcp_http_probe_interval_seconds)
        deadline = time.monotonic() + timeout
        while True:
            status = await self.runtime.inspect(self.name)
            if status is not None and not status.running:
                raise McpEndpointNotReady(
                    f"container {self.name} exited ({status.state}) before accepting "
                    f"connections on {endpoint}"
                )
            try:
                _, writer = await asyncio.open_connection(host, port)
            except OSError:
                if time.monotonic() >= deadline:
                    raise McpEndpointNotReady(
                        f"MCP endpoint {endpoint} did not accept connections within {timeout:g}s"
                    ) from None
                await asyncio.sleep(interval)
                continue
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            return
