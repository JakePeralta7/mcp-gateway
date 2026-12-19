"""MCP connection template - Template Method pattern for the connection lifecycle.

The template fixes the order of a connection attempt:

    preflight -> ensure image -> open transport -> negotiate era -> list tools
    (modern: server/discover; legacy fallback: initialize handshake)

Subclasses only implement the transport-specific :meth:`_open_transport` step.
``connect()`` is an async context manager because an MCP connection is
long-lived: the transport and the ``ClientSession`` must stay open while the
session is in use. Entering and exiting every context manager inside one
``async with`` keeps them in the same task, which anyio (the MCP SDK's async
backbone) requires.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import (
    PromptListChangedNotification,
    ResourceListChangedNotification,
    ResourceUpdatedNotification,
    Tool,
    ToolListChangedNotification,
)

from mcp_gateway.config import settings
from mcp_gateway.env_scrub import scrub_gateway_env
from mcp_gateway.mcps.diagnostics import (
    McpDiagnostic,
    preflight_container,
    resolve_env,
    resolve_headers,
)
from mcp_gateway.mcps.primitives import PrimitivesCapture, capture_primitives
from mcp_gateway.mcps.runtime import (
    DEFAULT_EGRESS_NETWORK,
    DEFAULT_PROXIED_NETWORK,
    EGRESS_NETWORK_TIER,
    PROXIED_NETWORK_TIER,
    ContainerConfig,
    ContainerRuntime,
    ContainerStartFailed,
    McpEndpointNotReady,
    env_file_paths,
    runs_in_container,
)
from mcp_gateway.metrics import record_mcp_phase
from mcp_gateway.security.http_response_limit import CappedAsyncTransport

logger = logging.getLogger(__name__)

# Downstream protocol eras (spec 2026-07-28): "modern" negotiates via
# server/discover with per-request versions and no session/initialize/ping;
# "legacy" (<=2025-11-25) uses the initialize handshake. The installed SDK
# ClientSession supports both; connect() probes modern first.
ERA_MODERN = "modern"
ERA_LEGACY = "legacy"

_BUILTIN_NETWORKS = ("none", "bridge", "host")
_ADDRESS_MODES = ("auto", "network", "published")


async def resolve_http_endpoint(
    runtime: ContainerRuntime,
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
        raise ContainerStartFailed(f"container {name} did not publish port {http.container_port}")
    return f"http://127.0.0.1:{port}{http.path}"


# Redirect policy for the HTTP MCP client, mirroring proxy/webhook.py: only
# method- and body-preserving 307/308 responses are followed, at most
# _MAX_REDIRECTS hops, and every hop is re-screened before it is sent.
_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({307, 308})


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    """The (scheme, host, effective port) a redirect hop must stay on."""
    scheme = url.scheme.lower()
    port = url.port or (443 if scheme == "https" else 80)
    return scheme, (url.host or "").lower(), port


class _ScreenedRedirectTransport(httpx.AsyncBaseTransport):
    """Follow 307/308 redirects only within the resolved MCP endpoint's origin.

    A compromised http-transport MCP image must not be able to redirect the
    gateway process to arbitrary reachable URLs (cloud metadata, other
    host-loopback published ports) with catalog credential headers attached.
    So instead of httpx's blind ``follow_redirects``, every hop is screened
    against the endpoint origin ``resolve_http_endpoint`` produced (container
    name:port on the gateway network, or the published 127.0.0.1:port): a hop
    to any other origin, or one carrying userinfo, is not followed — the
    redirect response is returned as-is, exactly as httpx behaves with
    ``follow_redirects=False`` — and exceeding the hop bound raises
    ``httpx.TooManyRedirects``. Because hops never leave the endpoint origin,
    credential (e.g. ``Authorization``) headers can never cross origins;
    same-origin hops keep them, which a legitimate trailing-slash redirect
    from the same server may need.

    No DNS pinning, unlike ``proxy/webhook.py``: the endpoint host is a
    gateway-chosen Docker container name or the literal ``127.0.0.1``, never
    an attacker-controlled hostname, and screened hops introduce no new host,
    so there is no checked-vs-dialed resolution gap for pinning to close.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport, endpoint: str) -> None:
        self._inner = inner
        self._allowed_origin = _origin(httpx.URL(endpoint))
        self._max_redirects = _MAX_REDIRECTS

    def _screened_target(self, current: httpx.Request, location: str) -> httpx.URL | None:
        try:
            target = current.url.join(location)
        except httpx.InvalidURL:
            return None
        if target.userinfo or _origin(target) != self._allowed_origin:
            return None
        return target

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if _origin(request.url) != self._allowed_origin:
            raise httpx.RequestError(
                "refusing MCP request outside the resolved endpoint origin",
                request=request,
            )
        current = request
        followed = 0
        while True:
            response = await self._inner.handle_async_request(current)
            location = response.headers.get("location")
            if response.status_code not in _REDIRECT_STATUSES or not location:
                return response
            target = self._screened_target(current, location)
            if target is None:
                logger.warning(
                    "Refusing MCP redirect hop outside endpoint origin: %s -> %s",
                    _origin(current.url),
                    self._target_origin(current, location),
                )
                return response
            if followed >= self._max_redirects:
                await response.aclose()
                raise httpx.TooManyRedirects("Exceeded maximum allowed redirects.", request=current)
            # Close (without reading) the redirect body: following must not
            # let a hostile server make the gateway consume it.
            await response.aclose()
            followed += 1
            # 307/308 preserve method and body; the hop is same-origin, so
            # headers (including credentials) and extensions carry over.
            current = httpx.Request(
                method=current.method,
                url=target,
                headers=httpx.Headers(current.headers),
                stream=current.stream,
                extensions=dict(current.extensions),
            )

    @staticmethod
    def _target_origin(current: httpx.Request, location: str) -> tuple[str, str, int] | None:
        """Origin-only description of a refused Location, for logging.

        Origins carry no userinfo, path, query, or fragment, so nothing
        secret-bearing from a hostile Location header reaches the logs.
        """
        try:
            return _origin(current.url.join(location))
        except httpx.InvalidURL:
            return None

    async def aclose(self) -> None:
        await self._inner.aclose()


class _ClosingReadStream:
    """Read-stream proxy that signals when the downstream stream ends.

    The MCP dispatcher consumes the transport read stream until EOF and then
    simply stops: nothing in the SDK closes the surrounding ClientSession
    context, so without this signal a dead stdio child (or a closed HTTP
    stream) is only noticed by the heartbeat probe -- and not at all when the
    crash watchdog is disabled. The proxy forwards every item unchanged and
    sets closed when iteration ends or fails, which the manager races
    against a deliberate stop.
    """

    def __init__(self, stream: Any, closed: asyncio.Event) -> None:
        self._stream = stream
        self._closed = closed

    async def __aenter__(self) -> _ClosingReadStream:
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, *exc_info: Any) -> Any:
        return await self._stream.__aexit__(*exc_info)

    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        try:
            return await self._stream.__anext__()
        except BaseException:
            self._closed.set()
            raise

    async def receive(self) -> Any:
        try:
            return await self._stream.receive()
        except BaseException:
            self._closed.set()
            raise

    async def aclose(self) -> None:
        await self._stream.aclose()

    @property
    def last_context(self) -> Any:
        """Sender contextvars snapshot, when the wrapped stream carries one.

        The dispatcher reads this attribute off the read stream to run
        inbound handlers in the sender's context; the proxy must not hide it.
        """
        return getattr(self._stream, "last_context", None)


@dataclass
class ConnectionResult:
    """Result of a successful MCP connection."""

    tools: list[Tool]
    diagnostic: McpDiagnostic
    session: ClientSession
    read_stream: Any
    write_stream: Any
    # Set when the transport read stream ends (or fails): the session can no
    # longer serve requests. None for callers that do not track closure.
    closed: asyncio.Event | None = None
    # Negotiated downstream era: ERA_MODERN (server/discover) or ERA_LEGACY
    # (initialize handshake), plus the negotiated protocol version string.
    era: str = ERA_LEGACY
    protocol_version: str | None = None
    # Downstream tools/list result cache hints, modern era only (legacy
    # results declare none on the wire; the SDK's 0/private defaults are
    # not treated as declared hints, so legacy stays None).
    list_ttl_ms: int | None = None
    list_cache_scope: str | None = None
    # Primitives substrate snapshot (capabilities + resources/templates/
    # prompts inventories) captured at connect; degrades per primitive
    # inside the capture, never failing the connect itself.
    primitives: PrimitivesCapture = field(default_factory=PrimitivesCapture)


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
        runtime: ContainerRuntime,
        cfg: ContainerConfig,
        name: str,
        ws_slug: str = "",
        *,
        ca_bundle_path: str | None = None,
        skip_preflight: bool = False,
        tools_list_changed_handler: Callable[[], None] | None = None,
        resources_list_changed_handler: Callable[[], None] | None = None,
        prompts_list_changed_handler: Callable[[], None] | None = None,
        resource_updated_handler: Callable[[str], None] | None = None,
    ) -> None:
        self.runtime = runtime
        self.cfg = cfg
        self.name = name
        self.ws_slug = ws_slug
        self.ca_bundle_path = ca_bundle_path
        self.skip_preflight = skip_preflight
        # Invoked (synchronously; the callback schedules the refresh) when
        # the downstream sends notifications/tools/list_changed. The
        # manager attaches it for run-path connections; test/preflight
        # connections leave it None and notifications stay unobserved,
        # exactly as before T27b.
        self.tools_list_changed_handler = tools_list_changed_handler
        # Same pattern for downstream resources/prompts list_changed
        # (T30a substrate): the manager schedules a primitives recapture.
        self.resources_list_changed_handler = resources_list_changed_handler
        self.prompts_list_changed_handler = prompts_list_changed_handler
        # Downstream notifications/resources/updated (T30b): the manager
        # forwards the ORIGINAL uri to the gateway's subscription
        # registry, which re-namespaces and fans out to subscribed agent
        # sessions. Contents are never snapshotted here.
        self.resource_updated_handler = resource_updated_handler

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[ConnectionResult]:
        """Run the template and yield the connected session.

        The transport and session stay open for the duration of the ``async
        with`` block and are torn down on exit.
        """
        if not self.skip_preflight:
            await self._preflight()
        await self._ensure_image()
        self._validate_transport()
        async with self._open_transport() as (read, write):
            # Watch the transport read stream so the manager learns about a
            # dead downstream even when the heartbeat watchdog is disabled.
            closed = asyncio.Event()
            watched_read = _ClosingReadStream(read, closed)
            # message_handler is only installed when a refresh callback
            # exists, so handler-less connections keep the SDK default
            # (notifications observed and dropped by the session layer).
            session_kwargs: dict[str, Any] = {}
            if (
                self.tools_list_changed_handler is not None
                or self.resources_list_changed_handler is not None
                or self.prompts_list_changed_handler is not None
                or self.resource_updated_handler is not None
            ):
                session_kwargs["message_handler"] = self._downstream_message_handler
            async with ClientSession(watched_read, write, **session_kwargs) as session:
                # Phase: initialize (era negotiation: discover -> initialize)
                with self._timed_phase("initialize"):
                    era = await self._negotiate_era(session)

                # Phase: list_tools. The single uncursored fetch is unchanged
                # (a downstream nextCursor, if any, stays out of scope);
                # the modern result's cache hints are captured alongside.
                with self._timed_phase("list_tools"):
                    listed = await session.list_tools()
                    tools = list(listed.tools)
                list_ttl_ms = listed.ttl_ms if era == ERA_MODERN else None
                list_cache_scope = listed.cache_scope if era == ERA_MODERN else None

                # Primitives substrate (both eras; capture is
                # connect-synchronous -- modern downstream change feeds
                # ride the manager listen driver): snapshot capabilities + advertised
                # resources/templates/prompts. Failures degrade per
                # primitive inside the capture and never fail the connect.
                primitives = await capture_primitives(session)

                yield ConnectionResult(
                    tools=tools,
                    diagnostic=self._success_diagnostic(),
                    session=session,
                    read_stream=read,
                    write_stream=write,
                    closed=closed,
                    era=era,
                    protocol_version=session.protocol_version,
                    list_ttl_ms=list_ttl_ms,
                    list_cache_scope=list_cache_scope,
                    primitives=primitives,
                )

    async def _downstream_message_handler(self, message: Any) -> None:
        """ClientSession ``message_handler``: schedule substrate refreshes.

        The SDK tees validated server notifications (and transport
        exceptions) here. The three ``list_changed`` notifications
        (tools/resources/prompts) synchronously invoke their manager
        callbacks, which schedule re-lists off the read loop -- awaiting
        I/O inside the handler would stall notification delivery for
        every other message on this session. All other messages
        (including transport exceptions, whose recovery the watchdog
        owns) are ignored.
        """
        if isinstance(message, ToolListChangedNotification):
            if self.tools_list_changed_handler is not None:
                self.tools_list_changed_handler()
        elif isinstance(message, ResourceListChangedNotification):
            if self.resources_list_changed_handler is not None:
                self.resources_list_changed_handler()
        elif isinstance(message, PromptListChangedNotification):
            if self.prompts_list_changed_handler is not None:
                self.prompts_list_changed_handler()
        elif isinstance(message, ResourceUpdatedNotification):
            if self.resource_updated_handler is not None:
                self.resource_updated_handler(str(message.params.uri))
        # Transport exceptions are ignored: session recovery is the
        # watchdog's job.

    async def _negotiate_era(self, session: ClientSession) -> str:
        """Probe the modern era first, fall back to the legacy handshake.

        The spec-2026-07-28 era has no session or ``initialize``: a modern
        server answers ``server/discover`` and then expects per-request
        protocol versions (the SDK stamps them after ``discover()`` adopts
        the result, including the ``Mcp-Method``/``Mcp-Name`` /
        ``Mcp-Protocol-Version`` headers on HTTP). A legacy server rejects
        ``server/discover`` (typically ``METHOD_NOT_FOUND``), and the same
        session then runs the unchanged ``initialize()`` handshake. Any
        discover failure falls back — the legacy result only fails the
        connect when the handshake itself fails. Dual-era servers are
        preferentially taken as modern.
        """
        try:
            await session.discover()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - any probe failure means legacy fallback
            logger.debug(
                "server/discover probe failed for %s; falling back to initialize",
                self.name,
                exc_info=True,
            )
            await session.initialize()
            return ERA_LEGACY
        return ERA_MODERN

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
                # A stdio entry that opted into a tier network (gateway,
                # egress, or proxied) needs it to exist before
                # `docker run --network <name>`. Compose pre-creates the
                # gateway network (the app is attached) and, since T24b, the
                # proxied network (the egress-proxy service attaches to it,
                # internal: true), but no service attaches to the open
                # egress network, so this ensure is what creates that tier
                # on first use; for the proxied tier it is the fallback that
                # must also create the network internal (ensure_network in
                # the runtime handles the flag).
                # Only the configured tier names are ensured here, so a
                # legacy snapshot naming an arbitrary network cannot create
                # one at launch (the runtime clamp launches it with none).
                gateway = (settings.mcp_gateway_network or "").strip()
                egress = (settings.mcp_egress_network or "").strip() or DEFAULT_EGRESS_NETWORK
                proxied = (settings.mcp_proxied_network or "").strip() or DEFAULT_PROXIED_NETWORK
                tier_networks = {n for n in (gateway, egress, proxied) if n}
                # A snapshot may still carry a tier keyword; resolve it to
                # the configured name the runtime clamp will launch on.
                keyword = self.cfg.network.strip()
                if keyword == EGRESS_NETWORK_TIER:
                    network = egress
                elif keyword == PROXIED_NETWORK_TIER:
                    network = proxied
                else:
                    network = self.cfg.network
                if not self.cfg.disable_network and network in tier_networks:
                    await self.runtime.ensure_network(network)
                await self.runtime.remove(self.name)
                argv = self.runtime.run_argv(self.cfg, self.name)
                paths = env_file_paths(argv)
                params = StdioServerParameters(
                    command=argv[0],
                    args=argv[1:] if len(argv) > 1 else [],
                    # Secrets are delivered via the private --env-file; do not
                    # duplicate them into the CLI child's environment.
                    env=scrub_gateway_env(),
                )
                try:
                    streams = await stack.enter_async_context(stdio_client(params))
                except BaseException:
                    await self.runtime.cleanup_env_files(paths)
                    raise
                # Schedule env-file cleanup for when the transport context exits.
                # The docker CLI reads the file during container creation, which
                # happens inside stdio_client. We must not delete it until the
                # transport is fully torn down.
                stack.push_async_callback(self.runtime.cleanup_env_files, paths)
            yield streams[0], streams[1]


class HttpMcpConnection(McpConnection):
    """MCP connection over Streamable HTTP transport."""

    def __init__(
        self,
        runtime: ContainerRuntime,
        cfg: ContainerConfig,
        name: str,
        ws_slug: str = "",
        *,
        ca_bundle_path: str | None = None,
        skip_preflight: bool = False,
        address_mode: str = "auto",
        in_container: bool | None = None,
    ) -> None:
        super().__init__(
            runtime,
            cfg,
            name,
            ws_slug,
            ca_bundle_path=ca_bundle_path,
            skip_preflight=skip_preflight,
        )
        self.address_mode = address_mode
        self.in_container = runs_in_container() if in_container is None else in_container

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
                # Names are deterministic; a container left behind by a failed
                # attempt would make the next `docker run --name` fail forever.
                await self.runtime.remove(self.name)
                paths = await self.runtime.start(cfg, self.name)
                # The detached container outlives `start()`. Register cleanup on
                # the transport stack so readiness/initialize failures, watchdogs
                # and deliberate disconnects all remove it exactly once.
                stack.push_async_callback(self.runtime.remove, self.name)
                # The container has already read its env file at this point.
                stack.push_async_callback(self.runtime.cleanup_env_files, paths)
                endpoint = await self._resolve_endpoint(cfg)
                await self._wait_for_endpoint(endpoint)
            client = await stack.enter_async_context(self._http_client(cfg, endpoint))
            streams = await stack.enter_async_context(
                streamable_http_client(endpoint, http_client=client)  # type: ignore[arg-type]
            )
            yield streams[0], streams[1]

    async def _resolve_endpoint(self, cfg: ContainerConfig) -> str:
        return await resolve_http_endpoint(
            self.runtime,
            cfg,
            self.name,
            address_mode=self.address_mode,
            in_container=self.in_container,
        )

    def _http_client(self, cfg: ContainerConfig, endpoint: str) -> httpx.AsyncClient:
        http = cfg.http
        headers = resolve_headers(http.headers if http else None, resolve_env(cfg.env))
        verify: str | bool = True
        if self.ca_bundle_path and Path(self.ca_bundle_path).is_file():
            verify = self.ca_bundle_path
        # The transport caps *decoded* response bytes: an MCP HTTP server
        # (or a MITM) cannot memory-bomb the gateway with a compressed
        # payload that expands without bound. See security/http_response_limit.
        # Redirects are never followed blindly at client level: the screened
        # transport (outermost, so every hop's response is capped too)
        # follows only 307/308 hops that stay on the resolved endpoint's
        # origin, at most _MAX_REDIRECTS times. See _ScreenedRedirectTransport.
        return httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(
                settings.mcp_http_request_timeout_seconds,
                read=settings.mcp_http_sse_read_timeout_seconds,
            ),
            headers=headers or None,
            transport=_ScreenedRedirectTransport(
                CappedAsyncTransport(httpx.AsyncHTTPTransport(verify=verify)), endpoint
            ),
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
                reader, writer = await asyncio.open_connection(host, port)
                try:
                    # TCP accept alone is not readiness: a proxy or a half-started
                    # server can accept before the MCP endpoint can serve.
                    request = (
                        f"GET {parts.path or '/'} HTTP/1.1\r\n"
                        f"Host: {host}:{port}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode()
                    writer.write(request)
                    await asyncio.wait_for(writer.drain(), timeout=2.0)
                    head = await asyncio.wait_for(reader.read(64), timeout=2.0)
                finally:
                    writer.close()
                    with suppress(OSError):
                        await writer.wait_closed()
            except OSError, TimeoutError:
                head = b""
            if head.startswith(b"HTTP/"):
                return
            if time.monotonic() >= deadline:
                raise McpEndpointNotReady(
                    f"MCP endpoint {endpoint} did not answer HTTP requests within {timeout:g}s"
                ) from None
            await asyncio.sleep(interval)


# -- Transport adapter factories -------------------------------------------
# Registered in ``mcps/runtime/registry.py:TRANSPORT_ADAPTERS`` beside the
# container-runtime adapters. Both factories share one call signature so the
# manager can construct either transport through the spec lookup; each wraps
# its existing connection class and keeps that class's own kwargs.


def make_stdio_connection(
    runtime: ContainerRuntime,
    cfg: ContainerConfig,
    name: str,
    ws_slug: str = "",
    *,
    ca_bundle_path: str | None = None,
    skip_preflight: bool = False,
    address_mode: str = "auto",
    in_container: bool | None = None,
) -> StdioMcpConnection:
    """Build a stdio connection; HTTP-only options are accepted and ignored."""
    del ca_bundle_path, address_mode, in_container  # stdio dials no endpoint
    return StdioMcpConnection(runtime, cfg, name, ws_slug, skip_preflight=skip_preflight)


def make_http_connection(
    runtime: ContainerRuntime,
    cfg: ContainerConfig,
    name: str,
    ws_slug: str = "",
    *,
    ca_bundle_path: str | None = None,
    skip_preflight: bool = False,
    address_mode: str = "auto",
    in_container: bool | None = None,
) -> HttpMcpConnection:
    """Build an HTTP connection with the endpoint-resolution options.

    Fails fast at construction when the launch spec has no HTTP target,
    so an invalid http spec is rejected before any image ensure/run
    (the connection's own ``_validate_transport`` hook remains as a
    backstop for direct construction).
    """
    if cfg.http is None:
        raise ValueError(
            f"connection {name!r} declares transport 'http' but its launch spec has no HTTP target"
        )
    return HttpMcpConnection(
        runtime,
        cfg,
        name,
        ws_slug,
        ca_bundle_path=ca_bundle_path,
        skip_preflight=skip_preflight,
        address_mode=address_mode,
        in_container=in_container,
    )
