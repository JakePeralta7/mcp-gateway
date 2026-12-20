"""Public client facades: synchronous and asynchronous.

Both facades share the same core: the registry, the plugin chain, the retry
policy and the result/error mapping. Only the transport call and the executor
(``send`` vs ``await send``) differ, which the parity test keeps honest.

The token is held as a :class:`~pydantic.SecretStr`; the only public token state
is :attr:`McpGatewayClient.token_configured`. Bearer tokens are the only
credential: the client never manages cookies or CSRF.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from types import TracebackType

from pydantic import SecretStr

from .errors import ConfigurationError
from .executor import AsyncExecutor, OperationResult, SyncExecutor
from .operations import default_registry
from .plugins.base import BodyValue, Plugin, PluginChain, QueryValue
from .plugins.builtin import (
    AuthPlugin,
    CorrelationPlugin,
    RedactionPlugin,
    UrlGuardPlugin,
)
from .registry import OperationRegistry
from .resources import (
    AdminWorkspacesResource,
    AgentsResource,
    AuditResource,
    CacheResource,
    GroupsResource,
    McpsResource,
    MeResource,
    PoliciesResource,
    Resources,
    SkillsResource,
    WorkspacesResource,
)
from .retry import RetryPolicy
from .transport import (
    AsyncTransport,
    HttpxAsyncTransport,
    HttpxSyncTransport,
    SyncTransport,
    Timeout,
    normalize_base_url,
)

__all__ = ["AsyncMcpGatewayClient", "McpGatewayClient"]


def _require_token(token: SecretStr) -> SecretStr:
    if not isinstance(token, SecretStr):
        raise ConfigurationError("the bearer token must be a pydantic SecretStr")
    return token


def _build_chain(
    base_url: str,
    token: SecretStr,
    plugins: Sequence[Plugin],
    *,
    allow_private_network: bool,
    resolver: Callable[[str], Iterable[str]] | None,
) -> PluginChain:
    """Merge caller plugins with the built-in defaults and validate the chain.

    Protected defaults (URL guard, bearer auth) can never be replaced: passing
    a plugin with the same id is a configuration error. Non-protected defaults
    (correlation) is replaced by a caller plugin with the same id, e.g. to
    pass a configured ``traceparent``. Caller redaction plugins are merged into
    the token-seeded default instead of replacing it, so token scrubbing is
    always active.
    """
    token_redaction = RedactionPlugin(secrets=[token])
    defaults: tuple[Plugin, ...] = (
        UrlGuardPlugin(
            base_url,
            allow_private_network=allow_private_network,
            resolver=resolver,
        ),
        AuthPlugin(token),
        CorrelationPlugin(),
        # The bearer token is a configured secret so it is scrubbed from error
        # details even when it appears outside an Authorization header.
        token_redaction,
    )
    provided = tuple(plugins)
    provided_ids = {plugin.id for plugin in provided}
    redactions: list[RedactionPlugin] = []
    for plugin in provided:
        if plugin.id != "redaction":
            continue
        if not isinstance(plugin, RedactionPlugin):
            raise ConfigurationError(
                "a plugin with id 'redaction' must be a RedactionPlugin so token"
                " redaction stays active"
            )
        redactions.append(plugin)
    merged: list[Plugin] = []
    for plugin in defaults:
        if plugin is token_redaction:
            combined = token_redaction
            for extra in redactions:
                combined = combined.merged_with(extra)
            merged.append(combined)
        elif plugin.protected or plugin.id not in provided_ids:
            merged.append(plugin)
    merged.extend(plugin for plugin in provided if plugin.id != "redaction")
    return PluginChain.build(merged, required=frozenset({"auth", "url_guard"}))


class McpGatewayClient:
    """Synchronous mcp-gateway public API client.

    ``allow_insecure_http`` is only for an explicit operator opt-in (plain http
    base URL, e.g. a local gateway); ``allow_private_network`` is only for
    local or intranet mcp-gateway instances.
    """

    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        timeout: Timeout | None = None,
        retry: RetryPolicy | None = None,
        plugins: Sequence[Plugin] = (),
        registry: OperationRegistry | None = None,
        transport: SyncTransport | None = None,
        allow_private_network: bool = False,
        allow_insecure_http: bool = False,
        resolver: Callable[[str], Iterable[str]] | None = None,
    ) -> None:
        self._token = _require_token(token)
        self._base_url = normalize_base_url(base_url, allow_insecure_http=allow_insecure_http)
        self._registry = registry if registry is not None else default_registry()
        self._registry.validate()
        self._transport = transport if transport is not None else HttpxSyncTransport()
        chain = _build_chain(
            self._base_url,
            self._token,
            plugins,
            allow_private_network=allow_private_network,
            resolver=resolver,
        )
        self._executor = SyncExecutor(
            self._transport,
            registry=self._registry,
            base_url=self._base_url,
            chain=chain,
            retry=retry,
            timeout=timeout,
        )
        self._resources = Resources(self._executor.execute)

    @property
    def token_configured(self) -> bool:
        """Whether a non-empty bearer token is configured (never the token)."""
        return bool(self._token.get_secret_value())

    @property
    def base_url(self) -> str:
        """The normalized base URL (always ends in ``/api/v1``)."""
        return self._base_url

    @property
    def admin_workspaces(self) -> AdminWorkspacesResource:
        return self._resources.admin_workspaces

    @property
    def agents(self) -> AgentsResource:
        return self._resources.agents

    @property
    def audit(self) -> AuditResource:
        return self._resources.audit

    @property
    def cache(self) -> CacheResource:
        return self._resources.cache

    @property
    def groups(self) -> GroupsResource:
        return self._resources.groups

    @property
    def mcps(self) -> McpsResource:
        return self._resources.mcps

    @property
    def me(self) -> MeResource:
        return self._resources.me

    @property
    def policies(self) -> PoliciesResource:
        return self._resources.policies

    @property
    def skills(self) -> SkillsResource:
        return self._resources.skills

    @property
    def workspaces(self) -> WorkspacesResource:
        return self._resources.workspaces

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation."""
        return self._executor.execute(
            operation_id,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )

    def close(self) -> None:
        """Close the underlying transport."""
        self._transport.close()

    def __enter__(self) -> McpGatewayClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(base_url={self._base_url!r},"
            f" token_configured={self.token_configured!r})"
        )


class AsyncMcpGatewayClient:
    """Asynchronous mcp-gateway public API client mirroring :class:`McpGatewayClient`.

    Typed resources are synchronous by nature; async consumers call
    :meth:`execute` with an operation id.
    """

    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        timeout: Timeout | None = None,
        retry: RetryPolicy | None = None,
        plugins: Sequence[Plugin] = (),
        registry: OperationRegistry | None = None,
        transport: AsyncTransport | None = None,
        allow_private_network: bool = False,
        allow_insecure_http: bool = False,
        resolver: Callable[[str], Iterable[str]] | None = None,
    ) -> None:
        self._token = _require_token(token)
        self._base_url = normalize_base_url(base_url, allow_insecure_http=allow_insecure_http)
        self._registry = registry if registry is not None else default_registry()
        self._registry.validate()
        self._transport = transport if transport is not None else HttpxAsyncTransport()
        chain = _build_chain(
            self._base_url,
            self._token,
            plugins,
            allow_private_network=allow_private_network,
            resolver=resolver,
        )
        self._executor = AsyncExecutor(
            self._transport,
            registry=self._registry,
            base_url=self._base_url,
            chain=chain,
            retry=retry,
            timeout=timeout,
        )

    @property
    def token_configured(self) -> bool:
        """Whether a non-empty bearer token is configured (never the token)."""
        return bool(self._token.get_secret_value())

    @property
    def base_url(self) -> str:
        """The normalized base URL (always ends in ``/api/v1``)."""
        return self._base_url

    async def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation."""
        return await self._executor.execute(
            operation_id,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )

    async def aclose(self) -> None:
        """Close the underlying async transport."""
        await self._transport.aclose()

    async def __aenter__(self) -> AsyncMcpGatewayClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(base_url={self._base_url!r},"
            f" token_configured={self.token_configured!r})"
        )
