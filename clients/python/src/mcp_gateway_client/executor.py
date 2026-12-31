"""Operation execution: preparation, plugin pipeline, retries and result mapping.

The executor is the single owner of retries and the only place that turns a
raw response into a typed result or an :class:`McpGatewayClientError`. It never
branches on an operation id: method, path, retry safety, timeout and models all
come from the registry metadata.

Two thin executors share :class:`_ExecutorCore`: :class:`SyncExecutor` sends
through a ``SyncTransport`` and :class:`AsyncExecutor` awaits an
``AsyncTransport``. Everything else - path rendering, plugin contexts, retry
decisions, error mapping and the circuit breaker - is identical and covered by
the sync/async parity test.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, NoReturn
from urllib.parse import quote

from pydantic import BaseModel, ValidationError

from .errors import (
    ConfigurationError,
    McpGatewayClientError,
    PluginError,
    ProtocolError,
    RateLimitedError,
    TransportError,
    error_from_response,
)
from .plugins.base import (
    BodyValue,
    ErrorContext,
    PluginChain,
    PluginIssue,
    QueryValue,
    RequestContext,
    ResponseContext,
)
from .registry import Operation, OperationRegistry, path_placeholders
from .retry import RetryDecision, RetryPolicy
from .transport import (
    DEFAULT_TIMEOUT,
    AsyncTransport,
    PreparedRequest,
    RawResponse,
    SyncTransport,
    Timeout,
)

__all__ = [
    "CircuitBreaker",
    "CircuitState",
    "OperationResult",
    "PluginIssue",
    "SyncExecutor",
    "AsyncExecutor",
]

Clock = Callable[[], float]
Sleep = Callable[[float], None]
AsyncSleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class OperationResult:
    """The typed outcome of one successful logical call."""

    operation_id: str
    status: int
    data: BaseModel | Mapping[str, Any] | list[Any] | None
    headers: Mapping[str, str]
    request_id: str | None
    attempts: int
    plugin_issues: tuple[PluginIssue, ...] = ()


class CircuitState(StrEnum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """In-process circuit breaker: short-circuit a dead peer, never retry.

    It opens after ``failure_threshold`` consecutive transport/5xx failures,
    stays open for ``recovery_timeout`` seconds (15 minutes by default) and
    then allows exactly one half-open probe. Any answered response - 4xx
    included - counts as success for the breaker: the peer is alive.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 900.0,
        clock: Clock = time.monotonic,
    ) -> None:
        if isinstance(failure_threshold, bool) or not isinstance(failure_threshold, int):
            raise ConfigurationError("circuit failure_threshold must be an integer >= 1")
        if failure_threshold < 1:
            raise ConfigurationError("circuit failure_threshold must be an integer >= 1")
        if recovery_timeout < 0:
            raise ConfigurationError("circuit recovery_timeout must be >= 0")
        self._failure_threshold = failure_threshold
        self._recovery_timeout = float(recovery_timeout)
        self._clock = clock
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        if self._opened_at is None:
            return CircuitState.CLOSED
        if self._clock() - self._opened_at >= self._recovery_timeout:
            return CircuitState.HALF_OPEN
        return CircuitState.OPEN

    def acquire(self) -> bool:
        """Allow one attempt or raise :class:`TransportError` when open.

        Returns ``True`` when this call owns the half-open probe slot.
        """
        state = self.state
        if state is CircuitState.OPEN:
            raise TransportError(
                "circuit breaker is open after repeated transport/5xx failures",
                retryable=False,
            )
        if state is CircuitState.HALF_OPEN:
            if self._probe_in_flight:
                raise TransportError(
                    "circuit breaker is half-open; a probe is already in flight",
                    retryable=False,
                )
            self._probe_in_flight = True
            return True
        return False

    def release_probe(self) -> None:
        """Release a half-open probe that ended without a recorded outcome.

        Called from BaseException-safe cleanup (for example asyncio
        cancellation) so a cancelled probe never wedges the breaker in
        ``half_open`` with ``_probe_in_flight`` stuck true.
        """
        self._probe_in_flight = False

    def record_success(self) -> None:
        """Close the circuit (also used for any answered 4xx)."""
        self._consecutive_failures = 0
        self._opened_at = None
        self._probe_in_flight = False

    def record_failure(self) -> None:
        """Count one transport/5xx failure and open the circuit when over the limit."""
        self._consecutive_failures += 1
        if self._opened_at is not None or self._consecutive_failures >= self._failure_threshold:
            self._opened_at = self._clock()
        self._probe_in_flight = False

    def record_status(self, status: int) -> None:
        """Record a final HTTP status: 5xx fails, everything else is a live peer."""
        if status >= 500:
            self.record_failure()
        else:
            self.record_success()


class _ExecutorCore:
    """Transport-independent half of both executors."""

    def __init__(
        self,
        *,
        registry: OperationRegistry,
        base_url: str,
        chain: PluginChain,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        breaker: CircuitBreaker | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._registry = registry
        self._base_url = base_url
        self._chain = chain
        self._retry = retry if retry is not None else RetryPolicy()
        self._timeout = timeout if timeout is not None else DEFAULT_TIMEOUT
        self._clock = clock
        self._breaker = breaker if breaker is not None else CircuitBreaker(clock=clock)

    def _resolve(self, operation_id: str) -> Operation:
        try:
            return self._registry.get(operation_id)
        except KeyError:
            raise ConfigurationError(f"unknown operation id: {operation_id!r}") from None

    def _context(
        self,
        operation: Operation,
        *,
        path_params: Mapping[str, object] | None,
        query: Mapping[str, QueryValue] | None,
        body: BodyValue,
        request_id: str | None,
    ) -> RequestContext:
        path = self._render_path(operation, path_params)
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return RequestContext(
            operation=operation,
            base_url=self._base_url,
            path=path,
            headers=headers,
            query=query,
            body=body,
            request_id=request_id,
        )

    @staticmethod
    def _render_path(operation: Operation, path_params: Mapping[str, object] | None) -> str:
        params = dict(path_params or {})
        placeholders = path_placeholders(operation.path)
        unknown = sorted(set(params) - set(placeholders))
        if unknown:
            raise ConfigurationError(
                f"{operation.id}: unexpected path parameter(s): {', '.join(unknown)}"
            )
        missing = [name for name in placeholders if name not in params]
        if missing:
            raise ConfigurationError(
                f"{operation.id}: missing path parameter(s): {', '.join(missing)}"
            )
        path = operation.path
        for name in placeholders:
            path = path.replace("{" + name + "}", _quote(str(params[name])))
        return path

    def _prepare(self, ctx: RequestContext, operation: Operation) -> PreparedRequest:
        timeout = self._timeout
        if operation.timeout_seconds is not None:
            timeout = replace(timeout, read=operation.timeout_seconds)
        content = _content(ctx.body.get())
        headers = ctx.headers.as_dict()
        if content is not None and not any(name.lower() == "content-type" for name in headers):
            # A plugin may have replaced the body after the context was built.
            headers["Content-Type"] = "application/json"
        return PreparedRequest(
            method=operation.method,
            url=ctx.url,
            headers=headers,
            content=content,
            timeout=timeout,
        )

    def _setup_request(self, ctx: RequestContext, operation: Operation) -> PreparedRequest:
        """Run request hooks and preparation, routing failures through _fail."""
        try:
            self._chain.before_request(ctx)
            return self._prepare(ctx, operation)
        except McpGatewayClientError as setup_error:
            self._fail(ctx, setup_error, attempts=0, duration_ms=0.0)
        except Exception as exc:
            self._fail(
                ctx,
                PluginError(f"request setup failed: {type(exc).__name__}: {exc}"),
                attempts=0,
                duration_ms=0.0,
            )

    @staticmethod
    def _map_success(
        operation: Operation, response: RawResponse
    ) -> BaseModel | Mapping[str, Any] | list[Any] | None:
        if response.status_code in (204, 205):
            if response.content:
                raise ProtocolError(
                    f"{operation.id} returned {response.status_code} with a body.",
                    status=response.status_code,
                    request_id=response.request_id,
                )
            return None
        if not response.content:
            if operation.response_model is None:
                return None
            raise ProtocolError(
                f"{operation.id} returned an empty body; expected"
                f" {operation.response_model.__name__}.",
                status=response.status_code,
                request_id=response.request_id,
            )
        try:
            payload = json.loads(response.content)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ProtocolError(
                f"{operation.id} returned a body that is not valid JSON.",
                status=response.status_code,
                request_id=response.request_id,
            ) from exc
        if operation.response_model is None:
            if not isinstance(payload, (dict, list)):
                raise ProtocolError(
                    f"{operation.id} returned a scalar body but declares no model.",
                    status=response.status_code,
                    request_id=response.request_id,
                )
            return payload
        try:
            return operation.response_model.model_validate(payload)
        except ValidationError as exc:
            raise ProtocolError(
                f"{operation.id} response did not match"
                f" {operation.response_model.__name__} ({exc.error_count()} error(s)).",
                status=response.status_code,
                request_id=response.request_id,
            ) from exc

    def _retry_decision(
        self,
        operation: Operation,
        *,
        attempts: int,
        elapsed: float,
        status: int | None = None,
        transport_error: bool = False,
        retry_after: float | None = None,
    ) -> RetryDecision:
        return self._retry.decide(
            method=operation.method,
            retry_safe=operation.retry_safe,
            attempts=attempts,
            elapsed=elapsed,
            status=status,
            transport_error=transport_error,
            retry_after=retry_after,
        )

    def _fail(
        self,
        ctx: RequestContext,
        error: McpGatewayClientError,
        *,
        attempts: int,
        duration_ms: float,
    ) -> NoReturn:
        error_ctx = ErrorContext(
            operation=ctx.operation,
            error=error,
            request_id=error.request_id,
            attempts=attempts,
            duration_ms=duration_ms,
            issues=list(ctx.plugin_issues),
        )
        self._chain.on_error(error_ctx)
        if error_ctx.redacted_message is not None:
            # A redacting plugin prepared a secret-free copy: apply it to the
            # error that actually leaves the process.
            error.message = error_ctx.redacted_message
            error.args = (error_ctx.redacted_message,)
        for name, value in error_ctx.details.items():
            if name == "error_message":
                continue
            error.add_note(f"{name}: {value}")
        for issue in error_ctx.plugin_issues:
            error.add_note(f"plugin {issue.plugin_id}: {issue.message}")
        raise error


class SyncExecutor(_ExecutorCore):
    """Blocking executor over a :class:`SyncTransport`."""

    def __init__(
        self,
        transport: SyncTransport,
        *,
        registry: OperationRegistry,
        base_url: str,
        chain: PluginChain,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        breaker: CircuitBreaker | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = time.sleep,
    ) -> None:
        super().__init__(
            registry=registry,
            base_url=base_url,
            chain=chain,
            retry=retry,
            timeout=timeout,
            breaker=breaker,
            clock=clock,
        )
        self._transport = transport
        self._sleep = sleep

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        operation = self._resolve(operation_id)
        ctx = self._context(
            operation,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )
        prepared = self._setup_request(ctx, operation)
        probe = False
        try:
            probe = self._breaker.acquire()
        except TransportError as breaker_error:
            # An open circuit is a failure like any other: on_error hooks (and
            # telemetry) must see it, so it goes through the same path.
            self._fail(ctx, breaker_error, attempts=0, duration_ms=0.0)
        try:
            started = self._clock()
            attempts = 0
            while True:
                attempts += 1
                try:
                    response = self._transport.send(prepared)
                except McpGatewayClientError as exc:
                    # Preserve typed client errors raised by the transport layer
                    # (e.g. mapped ResponseTooLargeError/ConfigurationError). They
                    # are not transient transport failures and must not be retried.
                    elapsed = self._clock() - started
                    self._fail(ctx, exc, attempts=attempts, duration_ms=elapsed * 1000)
                except Exception as exc:
                    elapsed = self._clock() - started
                    decision = self._retry_decision(
                        operation, attempts=attempts, elapsed=elapsed, transport_error=True
                    )
                    if decision.retry:
                        self._sleep(decision.delay or 0.0)
                        continue
                    self._breaker.record_failure()
                    self._fail(
                        ctx,
                        TransportError(
                            f"{operation.method} {operation.path} failed before a response:"
                            f" {type(exc).__name__}: {exc}",
                            request_id=prepared.headers.get("X-Request-ID"),
                            retryable=True,
                        ),
                        attempts=attempts,
                        duration_ms=elapsed * 1000,
                    )
                elapsed = self._clock() - started
                if 200 <= response.status_code < 300:
                    self._breaker.record_success()
                    try:
                        data = self._map_success(operation, response)
                    except McpGatewayClientError as mapping_error:
                        self._fail(
                            ctx, mapping_error, attempts=attempts, duration_ms=elapsed * 1000
                        )
                    return self._succeed(ctx, operation, response, data, attempts, elapsed)
                http_error = error_from_response(
                    status=response.status_code,
                    content=response.content,
                    headers=response.headers,
                    request_id=response.request_id,
                )
                decision = self._retry_decision(
                    operation,
                    attempts=attempts,
                    elapsed=elapsed,
                    status=response.status_code,
                    retry_after=(
                        http_error.retry_after if isinstance(http_error, RateLimitedError) else None
                    ),
                )
                if decision.retry:
                    self._sleep(decision.delay or 0.0)
                    continue
                self._breaker.record_status(response.status_code)
                self._fail(ctx, http_error, attempts=attempts, duration_ms=elapsed * 1000)
        finally:
            if probe:
                self._breaker.release_probe()

    def _succeed(
        self,
        ctx: RequestContext,
        operation: Operation,
        response: RawResponse,
        data: BaseModel | Mapping[str, Any] | list[Any] | None,
        attempts: int,
        elapsed: float,
    ) -> OperationResult:
        try:
            return self._succeed_response(ctx, operation, response, data, attempts, elapsed)
        except McpGatewayClientError as response_error:
            self._fail(ctx, response_error, attempts=attempts, duration_ms=elapsed * 1000)
        except Exception as exc:
            self._fail(
                ctx,
                PluginError(f"response handling failed: {type(exc).__name__}: {exc}"),
                attempts=attempts,
                duration_ms=elapsed * 1000,
            )

    def _succeed_response(
        self,
        ctx: RequestContext,
        operation: Operation,
        response: RawResponse,
        data: BaseModel | Mapping[str, Any] | list[Any] | None,
        attempts: int,
        elapsed: float,
    ) -> OperationResult:
        request_id = response.request_id or _header(response.headers, "x-request-id")
        response_ctx = ResponseContext(
            operation=operation,
            status=response.status_code,
            headers=response.headers,
            request_id=request_id,
            attempts=attempts,
            duration_ms=elapsed * 1000,
            data=data,
            issues=list(ctx.plugin_issues),
            _defer_success=True,
        )
        self._chain.after_response(response_ctx)
        self._chain.after_success(response_ctx)
        return OperationResult(
            operation_id=operation.id,
            status=response.status_code,
            data=data,
            headers=dict(response.headers),
            request_id=request_id,
            attempts=attempts,
            plugin_issues=response_ctx.plugin_issues,
        )


class AsyncExecutor(_ExecutorCore):
    """Awaitable executor over an :class:`AsyncTransport`; mirrors SyncExecutor."""

    def __init__(
        self,
        transport: AsyncTransport,
        *,
        registry: OperationRegistry,
        base_url: str,
        chain: PluginChain,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        breaker: CircuitBreaker | None = None,
        clock: Clock = time.monotonic,
        sleep: AsyncSleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            registry=registry,
            base_url=base_url,
            chain=chain,
            retry=retry,
            timeout=timeout,
            breaker=breaker,
            clock=clock,
        )
        self._transport = transport
        self._sleep = sleep

    async def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        operation = self._resolve(operation_id)
        ctx = self._context(
            operation,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )
        prepared = self._setup_request(ctx, operation)
        probe = False
        try:
            probe = self._breaker.acquire()
        except TransportError as breaker_error:
            self._fail(ctx, breaker_error, attempts=0, duration_ms=0.0)
        try:
            started = self._clock()
            attempts = 0
            while True:
                attempts += 1
                try:
                    response = await self._transport.send(prepared)
                except McpGatewayClientError as exc:
                    # Preserve typed client errors raised by the transport layer
                    # (e.g. mapped ResponseTooLargeError/ConfigurationError). They
                    # are not transient transport failures and must not be retried.
                    elapsed = self._clock() - started
                    self._fail(ctx, exc, attempts=attempts, duration_ms=elapsed * 1000)
                except Exception as exc:
                    elapsed = self._clock() - started
                    decision = self._retry_decision(
                        operation, attempts=attempts, elapsed=elapsed, transport_error=True
                    )
                    if decision.retry:
                        await self._sleep(decision.delay or 0.0)
                        continue
                    self._breaker.record_failure()
                    self._fail(
                        ctx,
                        TransportError(
                            f"{operation.method} {operation.path} failed before a response:"
                            f" {type(exc).__name__}: {exc}",
                            request_id=prepared.headers.get("X-Request-ID"),
                            retryable=True,
                        ),
                        attempts=attempts,
                        duration_ms=elapsed * 1000,
                    )
                elapsed = self._clock() - started
                if 200 <= response.status_code < 300:
                    self._breaker.record_success()
                    try:
                        data = self._map_success(operation, response)
                    except McpGatewayClientError as mapping_error:
                        self._fail(
                            ctx, mapping_error, attempts=attempts, duration_ms=elapsed * 1000
                        )
                    return self._succeed(ctx, operation, response, data, attempts, elapsed)
                http_error = error_from_response(
                    status=response.status_code,
                    content=response.content,
                    headers=response.headers,
                    request_id=response.request_id,
                )
                decision = self._retry_decision(
                    operation,
                    attempts=attempts,
                    elapsed=elapsed,
                    status=response.status_code,
                    retry_after=(
                        http_error.retry_after if isinstance(http_error, RateLimitedError) else None
                    ),
                )
                if decision.retry:
                    await self._sleep(decision.delay or 0.0)
                    continue
                self._breaker.record_status(response.status_code)
                self._fail(ctx, http_error, attempts=attempts, duration_ms=elapsed * 1000)
        finally:
            if probe:
                self._breaker.release_probe()

    def _succeed(
        self,
        ctx: RequestContext,
        operation: Operation,
        response: RawResponse,
        data: BaseModel | Mapping[str, Any] | list[Any] | None,
        attempts: int,
        elapsed: float,
    ) -> OperationResult:
        try:
            return self._succeed_response(ctx, operation, response, data, attempts, elapsed)
        except McpGatewayClientError as response_error:
            self._fail(ctx, response_error, attempts=attempts, duration_ms=elapsed * 1000)
        except Exception as exc:
            self._fail(
                ctx,
                PluginError(f"response handling failed: {type(exc).__name__}: {exc}"),
                attempts=attempts,
                duration_ms=elapsed * 1000,
            )

    def _succeed_response(
        self,
        ctx: RequestContext,
        operation: Operation,
        response: RawResponse,
        data: BaseModel | Mapping[str, Any] | list[Any] | None,
        attempts: int,
        elapsed: float,
    ) -> OperationResult:
        request_id = response.request_id or _header(response.headers, "x-request-id")
        response_ctx = ResponseContext(
            operation=operation,
            status=response.status_code,
            headers=response.headers,
            request_id=request_id,
            attempts=attempts,
            duration_ms=elapsed * 1000,
            data=data,
            issues=list(ctx.plugin_issues),
            _defer_success=True,
        )
        self._chain.after_response(response_ctx)
        self._chain.after_success(response_ctx)
        return OperationResult(
            operation_id=operation.id,
            status=response.status_code,
            data=data,
            headers=dict(response.headers),
            request_id=request_id,
            attempts=attempts,
            plugin_issues=response_ctx.plugin_issues,
        )


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _quote(value: str) -> str:
    return quote(value, safe="")


def _content(body: BodyValue) -> bytes | None:
    if body is None:
        return None
    if isinstance(body, BaseModel):
        return body.model_dump_json(exclude_unset=True).encode("utf-8")
    if isinstance(body, Mapping):
        return json.dumps(dict(body)).encode("utf-8")
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    raise ConfigurationError(
        f"request body must be a BaseModel, a mapping or bytes, got {type(body).__name__}"
    )
