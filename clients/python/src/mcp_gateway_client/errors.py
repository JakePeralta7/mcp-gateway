"""Errors raised by mcp-gateway-client.

mcp-gateway reports failures as RFC 9457 ``application/problem+json`` objects
with the ``code``, ``detail``, ``errors``, ``blockers`` and ``request_id``
extensions. The client parses that envelope exactly once, in
:func:`error_from_response`, and maps it onto the hierarchy below; nothing else
in the package re-parses an error body.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar

__all__ = [
    "RETRYABLE_STATUSES",
    "AuthenticationError",
    "ConfigurationError",
    "ConflictError",
    "FieldError",
    "McpGatewayClientError",
    "NotFoundError",
    "PermissionDeniedError",
    "PluginError",
    "ProtocolError",
    "RateLimitedError",
    "ServerError",
    "TransportError",
    "ValidationFailedError",
    "error_from_response",
]

#: Statuses a retry policy may repeat: rate limiting and transient gateway or
#: upstream failures. Everything else (including every other 4xx) is
#: deterministic.
RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class FieldError:
    """One entry of the problem envelope's ``errors`` array."""

    field: str
    code: str
    detail: str


class McpGatewayClientError(Exception):
    """Base class for every error raised by mcp-gateway-client.

    Attributes mirror mcp-gateway's problem envelope plus the HTTP context:
    ``code``, ``message`` (the canonical ``detail`` string), ``status``,
    ``errors`` (the typed field errors), ``fields`` (a grouped view of them),
    ``blockers``, ``request_id``, ``title``, ``type``, ``instance`` and
    ``retryable``.
    """

    default_code: ClassVar[str] = "mcp_gateway_client_error"
    default_retryable: ClassVar[bool] = False

    code: str
    message: str
    status: int | None
    errors: tuple[FieldError, ...]
    blockers: tuple[str, ...]
    request_id: str | None
    title: str | None
    type: str | None
    instance: str | None
    retryable: bool

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        errors: tuple[FieldError, ...] = (),
        blockers: tuple[str, ...] = (),
        request_id: str | None = None,
        title: str | None = None,
        type: str | None = None,
        instance: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = self.default_code if code is None else code
        self.status = status
        self.errors = tuple(errors)
        self.blockers = tuple(blockers)
        self.request_id = request_id
        self.title = title
        self.type = type
        self.instance = instance
        self.retryable = self.default_retryable if retryable is None else retryable

    @property
    def detail(self) -> str:
        """Alias for the envelope's canonical ``detail`` string."""
        return self.message

    @property
    def fields(self) -> dict[str, list[str]]:
        """The ``errors`` array grouped by field name."""
        grouped: dict[str, list[str]] = {}
        for entry in self.errors:
            grouped.setdefault(entry.field, []).append(entry.detail)
        return grouped

    def __str__(self) -> str:
        context = [self.code]
        if self.status is not None:
            context.append(f"HTTP {self.status}")
        if self.request_id:
            context.append(f"request_id={self.request_id}")
        return f"{self.message} ({'; '.join(context)})"


class ConfigurationError(McpGatewayClientError):
    """Invalid base URL, timeout, retry policy or plugin configuration."""

    default_code = "configuration_error"


class TransportError(McpGatewayClientError):
    """The request never produced an HTTP response (connect, timeout, TLS, DNS)."""

    default_code = "transport_error"
    default_retryable = True


class AuthenticationError(McpGatewayClientError):
    """HTTP 401: the bearer token is missing, invalid, expired or revoked."""

    default_code = "authentication_failed"


class PermissionDeniedError(McpGatewayClientError):
    """HTTP 403: the token is valid but forbidden or lacks the required scope."""

    default_code = "permission_denied"


class NotFoundError(McpGatewayClientError):
    """HTTP 404: the addressed object does not exist (or is not visible)."""

    default_code = "not_found"


class ConflictError(McpGatewayClientError):
    """HTTP 409: a revision conflict, a limit, or an object still in use."""

    default_code = "conflict"


class ValidationFailedError(McpGatewayClientError):
    """HTTP 400/422: the request body or parameters were rejected; see ``errors``."""

    default_code = "validation_failed"


class RateLimitedError(McpGatewayClientError):
    """HTTP 429: back off; ``retry_after`` carries the server hint in seconds."""

    default_code = "rate_limited"

    retry_after: float | None

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        retryable: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, retryable=retryable, **kwargs)
        self.retry_after = retry_after


class ServerError(McpGatewayClientError):
    """HTTP 5xx: the server failed; 502/503/504 are marked retryable."""

    default_code = "server_error"


class ProtocolError(McpGatewayClientError):
    """The response was not the JSON envelope the mcp-gateway API promises."""

    default_code = "protocol_error"


class PluginError(McpGatewayClientError):
    """A plugin aborted the call before it was sent."""

    default_code = "plugin_error"

    plugin_id: str | None

    def __init__(self, message: str, *, plugin_id: str | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.plugin_id = plugin_id


def error_from_response(
    *,
    status: int,
    content: bytes = b"",
    headers: Mapping[str, str] | None = None,
    request_id: str | None = None,
) -> McpGatewayClientError:
    """Map one mcp-gateway HTTP error response onto the typed hierarchy.

    The canonical ``{code, detail, title?, errors?, blockers?, request_id?}``
    problem envelope is parsed once here. A body that is not a JSON object is
    not fatal: the status still selects the typed class and the request id from
    the header is preserved, with ``code`` defaulting to ``http_<status>``.
    """
    response_headers = headers or {}
    retryable = status in RETRYABLE_STATUSES
    envelope = _parse_envelope(content)
    code = envelope.code if envelope is not None else f"http_{status}"
    message = envelope.message if envelope is not None and envelope.message else f"HTTP {status}"
    common: dict[str, Any] = {
        "code": code,
        "status": status,
        "errors": envelope.errors if envelope is not None else (),
        "blockers": envelope.blockers if envelope is not None else (),
        "request_id": (envelope.request_id if envelope is not None else None) or request_id,
        "title": envelope.title if envelope is not None else None,
        "type": envelope.type if envelope is not None else None,
        "instance": envelope.instance if envelope is not None else None,
    }
    if status == 401:
        return AuthenticationError(message, **common)
    if status == 403:
        return PermissionDeniedError(message, **common)
    if status == 404:
        return NotFoundError(message, **common)
    if status == 409:
        return ConflictError(message, **common)
    if status in (400, 422):
        return ValidationFailedError(message, **common)
    if status == 429:
        return RateLimitedError(message, retry_after=_retry_after(response_headers), **common)
    if 500 <= status <= 599:
        return ServerError(message, retryable=retryable, **common)
    return McpGatewayClientError(message, retryable=retryable, **common)


@dataclass(frozen=True, slots=True)
class _Envelope:
    code: str | None
    message: str | None
    errors: tuple[FieldError, ...]
    blockers: tuple[str, ...]
    request_id: str | None
    title: str | None
    type: str | None
    instance: str | None


def _parse_envelope(content: bytes) -> _Envelope | None:
    """Parse the problem envelope leniently; ``None`` for a non-object body."""
    if not content:
        return None
    try:
        payload = json.loads(content)
    except UnicodeDecodeError, ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    code = payload.get("code")
    detail = payload.get("detail")
    title = payload.get("title")
    return _Envelope(
        code=code if isinstance(code, str) and code else None,
        message=next(
            (value for value in (detail, title) if isinstance(value, str) and value),
            None,
        ),
        errors=_field_errors(payload.get("errors")),
        blockers=_blockers(payload.get("blockers")),
        request_id=_optional_str(payload.get("request_id")),
        title=_optional_str(title),
        type=_optional_str(payload.get("type")),
        instance=_optional_str(payload.get("instance")),
    )


def _field_errors(raw: Any) -> tuple[FieldError, ...]:
    if not isinstance(raw, list):
        return ()
    entries: list[FieldError] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        field = entry.get("field")
        code = entry.get("code")
        detail = entry.get("detail")
        if isinstance(field, str) and isinstance(code, str) and isinstance(detail, str):
            entries.append(FieldError(field=field, code=code, detail=detail))
    return tuple(entries)


def _blockers(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(entry for entry in raw if isinstance(entry, str) and entry)


def _optional_str(raw: Any) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = _header(headers, "retry-after")
    if value is None:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except TypeError, ValueError:
            return None
        if when is None or when.tzinfo is None:
            return None
        seconds = when.timestamp() - time.time()
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None
