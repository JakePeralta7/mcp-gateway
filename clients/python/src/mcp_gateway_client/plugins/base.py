"""Plugin protocol, typed contexts and the ordered plugin chain.

Plugins see only the typed context objects below: they can set headers, query
values and the body, but can never change the operation, method or path of a
request. The chain orders plugins by ``(not protected, slot, id)``; response and
error hooks run in reverse (middleware onion). Protected plugins own the
SECURITY/AUTH slots and the URL guard is the last request hook so it validates
the final, fully mutated URL.
"""

from __future__ import annotations

import re
from abc import ABC
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, ClassVar, Protocol
from urllib.parse import urlencode

from pydantic import BaseModel

from ..errors import ConfigurationError, PluginError

__all__ = [
    "BodyMutator",
    "BodyValue",
    "ErrorContext",
    "HeadersMutator",
    "OperationView",
    "Plugin",
    "PluginChain",
    "PluginIssue",
    "PluginSlot",
    "QueryMutator",
    "QueryValue",
    "RequestContext",
    "ResponseContext",
]

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


class OperationView(Protocol):
    """Read-only operation metadata as seen by plugins.

    :class:`~mcp_gateway_client.registry.Operation` satisfies it structurally;
    the protocol keeps the plugin layer independent of the registry layer.
    """

    @property
    def id(self) -> str: ...

    @property
    def method(self) -> str: ...

    @property
    def path(self) -> str: ...

    @property
    def resource(self) -> str: ...

    @property
    def required_scope(self) -> str: ...

    @property
    def request_model(self) -> type[BaseModel] | None: ...

    @property
    def response_model(self) -> type[BaseModel] | None: ...

    @property
    def retry_safe(self) -> bool: ...

    @property
    def retry_reason(self) -> str: ...

    @property
    def timeout_seconds(self) -> float | None: ...

    @property
    def api_version(self) -> str: ...

    @property
    def deprecated(self) -> bool: ...

    @property
    def summary(self) -> str: ...

    @property
    def path_params(self) -> tuple[str, ...]: ...


class PluginSlot(IntEnum):
    """Ordering slots; lower values run earlier in the request phase."""

    SECURITY = 100
    AUTH = 200
    CORRELATION = 300
    OBSERVABILITY = 500


@dataclass(frozen=True, slots=True)
class PluginIssue:
    """A non-fatal plugin failure recorded on the result or the raised error."""

    plugin_id: str
    message: str


#: A value a plugin may put in the query string.
type QueryValue = str | int | float | bool | None | Sequence[str | int | float | bool]

#: A value a plugin may put in the request body.
type BodyValue = BaseModel | Mapping[str, Any] | bytes | None


class HeadersMutator:
    """Write-only-by-controlled-API view over the request headers."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        self._values: dict[str, str] = dict(values or {})

    def set(self, name: str, value: str) -> None:
        """Set ``name`` to ``value``, replacing it case-insensitively."""
        if not isinstance(name, str) or not _HEADER_NAME_RE.match(name):
            raise ConfigurationError(f"invalid header name: {name!r}")
        if not isinstance(value, str) or any(char in value for char in "\r\n\0"):
            raise ConfigurationError(f"invalid value for header {name!r}: control characters")
        wanted = name.lower()
        for existing in self._values:
            if existing.lower() == wanted:
                self._values[existing] = value
                return
        self._values[name] = value

    def get(self, name: str, default: str | None = None) -> str | None:
        wanted = name.lower()
        for key, value in self._values.items():
            if key.lower() == wanted:
                return value
        return default

    def items(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._values.items())

    def as_dict(self) -> dict[str, str]:
        return dict(self._values)


class QueryMutator:
    """Controlled mutator for the query string."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, QueryValue] | None = None) -> None:
        self._values: dict[str, QueryValue] = dict(values or {})

    def set(self, name: str, value: QueryValue) -> None:
        if not isinstance(name, str) or not name:
            raise ConfigurationError(f"invalid query parameter name: {name!r}")
        self._values[name] = value

    def get(self, name: str, default: QueryValue = None) -> QueryValue:
        return self._values.get(name, default)

    def items(self) -> tuple[tuple[str, QueryValue], ...]:
        return tuple(self._values.items())

    def encoded(self) -> str:
        pairs = [
            (name, _query_value(value)) for name, value in self._values.items() if value is not None
        ]
        return urlencode(pairs, doseq=True) if pairs else ""


class BodyMutator:
    """Controlled mutator for the request body."""

    __slots__ = ("_value",)

    def __init__(self, value: BodyValue = None) -> None:
        self._value = value

    def replace(self, value: BodyValue) -> None:
        self._value = value

    def get(self) -> BodyValue:
        return self._value


def _query_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return [_query_value(item) for item in value]
    return value


class RequestContext:
    """What a plugin may see and mutate before the request is sent.

    ``operation``, ``method`` and ``path`` are read-only; the only mutators are
    ``headers.set``, ``query.set`` and ``body.replace``.
    """

    __slots__ = (
        "_base_url",
        "_body",
        "_headers",
        "_issues",
        "_operation",
        "_path",
        "_query",
        "_request_id",
    )

    def __init__(
        self,
        *,
        operation: OperationView,
        base_url: str,
        path: str,
        headers: Mapping[str, str] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
        issues: list[PluginIssue] | None = None,
    ) -> None:
        self._operation = operation
        self._base_url = base_url
        self._path = path
        self._headers = HeadersMutator(headers)
        self._query = QueryMutator(query)
        self._body = BodyMutator(body)
        self._request_id = request_id
        self._issues: list[PluginIssue] = issues if issues is not None else []

    @property
    def operation(self) -> OperationView:
        return self._operation

    @property
    def method(self) -> str:
        return self._operation.method

    @property
    def path(self) -> str:
        return self._path

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def url(self) -> str:
        """The URL as it currently stands, including the mutated query string."""
        query = self._query.encoded()
        return f"{self._base_url}{self._path}" + (f"?{query}" if query else "")

    @property
    def headers(self) -> HeadersMutator:
        return self._headers

    @property
    def query(self) -> QueryMutator:
        return self._query

    @property
    def body(self) -> BodyMutator:
        return self._body

    @property
    def request_id(self) -> str | None:
        return self._request_id

    @property
    def plugin_issues(self) -> tuple[PluginIssue, ...]:
        return tuple(self._issues)

    def _record_issue(self, issue: PluginIssue) -> None:
        self._issues.append(issue)


class ResponseContext:
    """Read-only view of a successful response for ``after_response`` hooks."""

    __slots__ = (
        "_attempts",
        "_data",
        "_defer_success",
        "_duration_ms",
        "_headers",
        "_issues",
        "_operation",
        "_request_id",
        "_status",
    )

    def __init__(
        self,
        *,
        operation: OperationView,
        status: int,
        headers: Mapping[str, str],
        request_id: str | None,
        attempts: int,
        duration_ms: float,
        data: BaseModel | Mapping[str, Any] | list[Any] | None,
        issues: list[PluginIssue],
        _defer_success: bool = False,
    ) -> None:
        self._operation = operation
        self._status = status
        self._headers = dict(headers)
        self._request_id = request_id
        self._attempts = attempts
        self._duration_ms = duration_ms
        self._data = data
        self._issues = issues
        self._defer_success = _defer_success

    @property
    def operation(self) -> OperationView:
        return self._operation

    @property
    def status(self) -> int:
        return self._status

    @property
    def headers(self) -> Mapping[str, str]:
        return dict(self._headers)

    @property
    def request_id(self) -> str | None:
        return self._request_id

    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def duration_ms(self) -> float:
        return self._duration_ms

    @property
    def data(self) -> BaseModel | Mapping[str, Any] | list[Any] | None:
        return self._data

    @property
    def plugin_issues(self) -> tuple[PluginIssue, ...]:
        return tuple(self._issues)

    @property
    def _success_deferred(self) -> bool:
        """True while the executor still needs to run every after_response hook."""
        return self._defer_success

    def _record_issue(self, issue: PluginIssue) -> None:
        self._issues.append(issue)


class ErrorContext:
    """The original typed error plus a place to attach redacted details.

    There is deliberately no way to clear the error or turn it into a success.
    """

    __slots__ = (
        "_attempts",
        "_details",
        "_duration_ms",
        "_error",
        "_issues",
        "_operation",
        "_redacted_message",
        "_request_id",
    )

    def __init__(
        self,
        *,
        operation: OperationView,
        error: Exception,
        request_id: str | None,
        attempts: int,
        duration_ms: float,
        issues: list[PluginIssue],
    ) -> None:
        self._operation = operation
        self._error = error
        self._request_id = request_id
        self._attempts = attempts
        self._duration_ms = duration_ms
        self._issues = issues
        self._details: dict[str, str] = {}
        self._redacted_message: str | None = None

    @property
    def operation(self) -> OperationView:
        return self._operation

    @property
    def error(self) -> Exception:
        return self._error

    @property
    def request_id(self) -> str | None:
        return self._request_id

    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def duration_ms(self) -> float:
        return self._duration_ms

    @property
    def details(self) -> Mapping[str, str]:
        return dict(self._details)

    def add_detail(self, name: str, value: str) -> None:
        """Attach one detail; callers are responsible for redacting it first."""
        if not isinstance(name, str) or not name:
            raise ValueError("detail name must be a non-empty string")
        self._details[name] = str(value)

    @property
    def redacted_message(self) -> str | None:
        """A secret-free copy of the error message, applied by the executor."""
        return self._redacted_message

    def set_redacted_message(self, message: str) -> None:
        """Record a redacted copy of the error message.

        The executor applies it to the raised error after every ``on_error``
        hook ran. There is deliberately no way to clear the error itself.
        """
        if not isinstance(message, str) or not message:
            raise ValueError("the redacted message must be a non-empty string")
        self._redacted_message = message

    @property
    def plugin_issues(self) -> tuple[PluginIssue, ...]:
        return tuple(self._issues)

    def _record_issue(self, issue: PluginIssue) -> None:
        self._issues.append(issue)


class Plugin(ABC):  # noqa: B024 - every hook is optional by design
    """Base class for request/response plugins."""

    id: ClassVar[str] = ""
    slot: ClassVar[PluginSlot] = PluginSlot.OBSERVABILITY
    protected: ClassVar[bool] = False
    best_effort: ClassVar[bool] = False

    def before_request(self, ctx: RequestContext) -> None:  # noqa: B027
        """Mutate the outgoing request; raising aborts before it is sent."""

    def after_response(self, ctx: ResponseContext) -> None:  # noqa: B027
        """Observe a successful response."""

    def after_success(self, ctx: ResponseContext) -> None:  # noqa: B027
        """Observe an operation that succeeded; runs after every response hook."""

    def on_error(self, ctx: ErrorContext) -> None:  # noqa: B027
        """Observe a failed call; raising never replaces the original error."""


class PluginChain:
    """An immutable, ordered set of plugins."""

    __slots__ = ("_plugins",)

    def __init__(self, plugins: Iterable[Plugin]) -> None:
        self._plugins: tuple[Plugin, ...] = tuple(plugins)

    @classmethod
    def build(
        cls, plugins: Iterable[Plugin], *, required: frozenset[str] = frozenset()
    ) -> PluginChain:
        """Sort ``plugins`` and enforce the chain invariants.

        Raises :class:`ConfigurationError` for duplicate ids, a missing
        ``required`` plugin, a protected plugin marked best-effort, or a
        consumer plugin trying to enter the reserved SECURITY/AUTH slots.
        """
        candidates = tuple(plugins)
        seen: set[str] = set()
        for plugin in candidates:
            if not plugin.id:
                raise ConfigurationError("every plugin needs a non-empty id")
            if plugin.id in seen:
                raise ConfigurationError(f"duplicate plugin id {plugin.id!r}")
            seen.add(plugin.id)
            if plugin.protected and plugin.best_effort:
                raise ConfigurationError(f"protected plugin {plugin.id!r} cannot be best-effort")
            if not plugin.protected and plugin.slot in (
                PluginSlot.SECURITY,
                PluginSlot.AUTH,
            ):
                raise ConfigurationError(
                    f"plugin {plugin.id!r} cannot use the reserved {plugin.slot.name} slot"
                )
        missing = sorted(required - seen)
        if missing:
            raise ConfigurationError(f"required plugin(s) missing: {', '.join(missing)}")
        ordered = sorted(
            candidates, key=lambda plugin: (not plugin.protected, int(plugin.slot), plugin.id)
        )
        return cls(ordered)

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        return self._plugins

    def plugin_ids(self) -> tuple[str, ...]:
        return tuple(plugin.id for plugin in self._plugins)

    def before_request(self, ctx: RequestContext) -> None:
        """Run request hooks; SECURITY plugins run last on the final URL."""
        for plugin in self._request_order():
            self._invoke(plugin, "before_request", ctx)

    def after_response(self, ctx: ResponseContext) -> None:
        """Run response hooks in reverse order."""
        for plugin in reversed(self._plugins):
            self._invoke(plugin, "after_response", ctx)

    def after_success(self, ctx: ResponseContext) -> None:
        """Run final success hooks in reverse order, after response hooks pass."""
        for plugin in reversed(self._plugins):
            self._invoke(plugin, "after_success", ctx)

    def on_error(self, ctx: ErrorContext) -> None:
        """Run error hooks in reverse order; never raises."""
        for plugin in reversed(self._plugins):
            try:
                self._invoke(plugin, "on_error", ctx)
            except PluginError as exc:
                ctx.error.add_note(
                    f"plugin {exc.plugin_id!r} failed during on_error: {exc.message}"
                )

    def _request_order(self) -> tuple[Plugin, ...]:
        # SECURITY-slot plugins are deferred to the end of the request phase so
        # they see the final URL after every other mutation.
        deferred = tuple(p for p in self._plugins if p.slot is PluginSlot.SECURITY)
        rest = tuple(p for p in self._plugins if p.slot is not PluginSlot.SECURITY)
        return (*rest, *deferred)

    @staticmethod
    def _invoke(
        plugin: Plugin,
        hook: str,
        ctx: RequestContext | ResponseContext | ErrorContext,
    ) -> None:
        try:
            getattr(plugin, hook)(ctx)
        except Exception as exc:
            if plugin.best_effort:
                ctx._record_issue(PluginIssue(plugin.id, f"{type(exc).__name__}: {exc}"))
                return
            raise PluginError(
                f"plugin {plugin.id!r} failed in {hook}: {exc}", plugin_id=plugin.id
            ) from exc
