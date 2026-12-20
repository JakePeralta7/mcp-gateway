"""Shared runtime state for gateway-admin-mcp.

This module is the leaf dependency for the tool helpers: it owns the single MCP
server instance, the injected mcp-gateway client, the per-call correlation ID,
the tool annotations, the read-only gate, error mapping and secret redaction.
Keeping it separate from ``server.py`` avoids the import cycle between the
entrypoint and the helper modules.

The API token is never stored here. The client holds it as a ``SecretStr``; this
module only keeps the list of configured secret *values* used to scrub error
text (populated once at startup, never logged).
"""

from __future__ import annotations

import inspect
import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from functools import wraps
from typing import Any, Protocol

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from mcp_gateway_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    FieldError,
    McpGatewayClientError,
    NotFoundError,
    PermissionDeniedError,
    PluginError,
    ProtocolError,
    RateLimitedError,
    ServerError,
    TransportError,
    ValidationFailedError,
)
from pydantic import BaseModel

from ._version import __version__

_NAME = "mcp-gateway-admin"
DEFAULT_MAX_ROWS = 100

logger = logging.getLogger(__name__)

mcp = MCPServer(
    _NAME,
    title="mcp-gateway Admin",
    description=(
        "Administer an mcp-gateway instance over its public /api/v1 REST API: "
        "workspaces, MCPs, agents, policies, groups, skills, audit and cache."
    ),
    instructions=(
        "mcp-gateway admin MCP. This server can administer the gateway; treat it "
        "as high privilege. Discovery tools are reads. Write tools exist only when "
        "the operator disabled read-only mode and declared a write-scope token; "
        "destructive tools additionally require confirm=true. Never invent ids: "
        "query the list/get tools first. Secrets, configuration, token management, "
        "bootstrap/login and ad-hoc audit SQL are deliberately not exposed."
    ),
    version=__version__,
)

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
WRITE_SAFE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
WRITE_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)

correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

# Set in server.main from settings; also consulted by the client-seam guard if a
# write helper is reached directly. Defaults are the secure ones: read-only and
# no declared write scope until settings say otherwise.
READ_ONLY_MODE = True
TOKEN_WRITE_SCOPE = False
MAX_ROWS = DEFAULT_MAX_ROWS

_secrets: list[str] = []


class AdminClient(Protocol):
    """Minimal structural surface the helpers need from the gateway client."""

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        request_id: str | None = None,
    ) -> Any: ...


_client: AdminClient | None = None

_SENSITIVE_KEY = re.compile(
    r"(?:^|_)(token|secret|password|passwd|pwd|credential|authorization|api_key)(?:$|_)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|credential|api_key|access_token)"
    r"\s*[:=]\s*([^\s,;&]+)"
)
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
# mcp-gateway credentials: REST API tokens (mcpapi_) and agent data-plane keys
# (mcpk_). Matching the shape catches a token that was never configured here.
_GATEWAY_TOKEN = re.compile(r"\b(?:mcpapi|mcpk)_[A-Za-z0-9_-]+")
_QUOTED = re.compile(r"'([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\"")
_QUOTED_SECRET = re.compile(r"(?i)(token|secret|password|passwd|pwd|credential|api_key|bearer)")


def configure_secrets(secrets: Iterable[str]) -> None:
    """Replace the configured secret values used for redaction.

    Called once at startup with the API token (and only that). The values are
    never logged, rendered or exposed; they exist solely to be scrubbed from
    messages that leave the process.
    """
    _secrets.clear()
    _secrets.extend(secret for secret in secrets if secret)


def _redact_quoted(match: re.Match[str]) -> str:
    """Redact secret-looking or long literals but keep short identifiers."""
    token = match.group(0)
    inner = token[1:-1]
    if _QUOTED_SECRET.search(inner) or len(inner) > 64:
        return "[REDACTED]"
    return token


def _redact_secrets(text: str, secrets: Iterable[str]) -> str:
    """Replace configured secret values verbatim, longest first."""
    for secret in sorted({secret for secret in secrets if secret}, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return text


def safe_message(exc: BaseException | str, *, secrets: Iterable[str] = ()) -> str:
    """Redact credentials and long literals from a driver message."""
    text = exc.strip() if isinstance(exc, str) else (str(exc).strip() or type(exc).__name__)
    text = _redact_secrets(text, (*_secrets, *(secrets or ())))
    text = _URL_USERINFO.sub(r"\1:[REDACTED]@", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _GATEWAY_TOKEN.sub("[REDACTED]", text)
    text = _SENSITIVE_VALUE.sub(r"\1=[REDACTED]", text)
    text = _QUOTED.sub(_redact_quoted, text)
    return text[:300]


class GatewayAdminMcpError(ToolError):
    """An anticipated tool failure with a machine-readable code.

    The optional problem fields preserve the gateway's RFC 9457 envelope
    (``code``, ``errors``, ``blockers``, ``request_id``) without ever carrying a
    secret: every text is redacted and bounded.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        problem_code: str | None = None,
        errors: Iterable[FieldError] = (),
        blockers: Iterable[str] = (),
        request_id: str | None = None,
    ) -> None:
        # ``code`` is the MCP's own stable mapping, never a server-controlled
        # string. Every other envelope field comes from the gateway (or a
        # proxy) and is redacted and bounded like free text, so a credential
        # echoed into a problem code, request id or field name cannot leak.
        self.code = code
        self.message = safe_message(message)
        self.problem_code = safe_message(problem_code) if problem_code else None
        self.errors = tuple(
            FieldError(
                field=safe_message(entry.field),
                code=safe_message(entry.code),
                detail=safe_message(entry.detail),
            )
            for entry in errors
        )
        self.blockers = tuple(safe_message(blocker) for blocker in blockers)
        self.request_id = safe_message(request_id) if request_id else None
        super().__init__(self._render())

    def _render(self) -> str:
        parts = [f"{self.code}: {self.message}"]
        if self.problem_code:
            parts.append(f"problem_code={self.problem_code}")
        if self.request_id:
            parts.append(f"request_id={self.request_id}")
        if self.errors:
            rendered = "; ".join(
                f"{entry.field}: {safe_message(entry.detail)}" for entry in self.errors[:5]
            )
            parts.append(f"errors=[{rendered}]")
        if self.blockers:
            rendered = "; ".join(safe_message(blocker) for blocker in self.blockers[:5])
            parts.append(f"blockers=[{rendered}]")
        return " ".join(parts)[:800]


def _read_only_cause(exc: BaseException) -> GatewayAdminMcpError | None:
    """Find a coded read-only error wrapped by the client's plugin chain."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, GatewayAdminMcpError):
            return cause
        cause = cause.__cause__
    return None


def error_code_for(exc: BaseException) -> str:
    """Map one exception to the MCP's stable error code."""
    read_only = _read_only_cause(exc)
    if read_only is not None:
        return read_only.code
    if isinstance(exc, GatewayAdminMcpError):
        return exc.code
    if isinstance(exc, RateLimitedError):
        return "RATE_LIMITED"
    if isinstance(exc, AuthenticationError):
        return "AUTH_FAILED"
    if isinstance(exc, PermissionDeniedError):
        return "FORBIDDEN"
    if isinstance(exc, NotFoundError):
        return "NOT_FOUND"
    if isinstance(exc, ConflictError):
        return "CONFLICT"
    if isinstance(exc, ValidationFailedError):
        return "INVALID_INPUT"
    if isinstance(exc, (ServerError, TransportError, ProtocolError)):
        return "UPSTREAM_ERROR"
    if isinstance(exc, ConfigurationError):
        return "CONFIG_ERROR"
    if isinstance(exc, PluginError):
        return "INTERNAL_ERROR"
    if isinstance(exc, McpGatewayClientError):
        return "UPSTREAM_ERROR"
    if isinstance(exc, ValueError):
        return "INVALID_INPUT"
    return "INTERNAL_ERROR"


def error_from_client(exc: McpGatewayClientError) -> GatewayAdminMcpError:
    """Translate a typed client error, preserving the problem envelope."""
    read_only = _read_only_cause(exc)
    if read_only is not None:
        return read_only
    message = exc.message or f"HTTP {exc.status}"
    if isinstance(exc, RateLimitedError) and exc.retry_after is not None:
        message = f"{message} retry_after={exc.retry_after:.0f}s"
    return GatewayAdminMcpError(
        error_code_for(exc),
        message,
        problem_code=exc.code,
        errors=exc.errors,
        blockers=exc.blockers,
        request_id=exc.request_id,
    )


def set_client(client: AdminClient | None) -> None:
    """Inject the gateway client. Production wiring does this in main()."""
    global _client
    _client = client


def get_client() -> AdminClient:
    """Return the injected client, failing closed if none was wired."""
    if _client is None:
        raise GatewayAdminMcpError("CONFIG_ERROR", "mcp-gateway client is not configured")
    return _client


def set_read_only(value: bool) -> None:
    """Record whether the process is running read-only."""
    global READ_ONLY_MODE
    READ_ONLY_MODE = value


def set_token_write_scope(value: bool) -> None:
    """Record the operator's declaration that the token has write scope."""
    global TOKEN_WRITE_SCOPE
    TOKEN_WRITE_SCOPE = value


def writes_enabled() -> bool:
    """Whether write tools may exist and writes may reach the client."""
    return not READ_ONLY_MODE and TOKEN_WRITE_SCOPE


def ensure_writes_allowed() -> None:
    """Fail closed when a write reaches a read-only or read-scope process."""
    if READ_ONLY_MODE:
        raise GatewayAdminMcpError(
            "READ_ONLY",
            "write operations are disabled; set MCP_GATEWAY_READ_ONLY=false to enable them",
        )
    if not TOKEN_WRITE_SCOPE:
        raise GatewayAdminMcpError(
            "READ_ONLY",
            "the token is not declared to have write scope; set"
            " MCP_GATEWAY_TOKEN_WRITE_SCOPE=true only for a write-scope token",
        )


def set_max_rows(value: int) -> None:
    """Set the hard cap on rows returned by a paginated list tool."""
    global MAX_ROWS
    MAX_ROWS = value


def get_max_rows() -> int:
    """Return the configured row cap for paginated list tools."""
    return MAX_ROWS


def require_confirm(confirm: bool, action: str) -> None:
    """Require an explicit confirmation for a destructive operation."""
    if not confirm:
        raise GatewayAdminMcpError(
            "CONFIRMATION_REQUIRED",
            f"{action}: pass confirm=true to proceed",
        )


def new_correlation_id() -> str:
    """Generate a short ID used in logs and as the X-Request-ID."""
    return uuid.uuid4().hex[:12]


def get_correlation_id() -> str | None:
    """Return the correlation ID for the current tool call, if any."""
    return correlation_id.get()


class _CorrelationFilter(logging.Filter):
    """Give records from third-party libraries a correlation ID."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = get_correlation_id() or "init"
        return True


_MAX_SAFE_ARG_TEXT = 200
_BULK_ARG_TYPES = (Mapping, list, tuple, set, frozenset)


def _safe_arg_text(value: Any) -> str:
    """Bound one argument's log text without rendering a huge payload."""
    if isinstance(value, (bytes, bytearray)):
        return f"<{type(value).__name__} len={len(value)}>"
    if isinstance(value, BaseModel):
        return f"<{type(value).__name__}>"
    if isinstance(value, _BULK_ARG_TYPES):
        return f"<{type(value).__name__} len={len(value)}>"
    return str(value)[:_MAX_SAFE_ARG_TEXT]


def _safe_args(
    fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Build a log-safe argument summary; secrets and bulk data are hidden."""
    try:
        bound: dict[Any, Any] = inspect.signature(fn).bind_partial(*args, **kwargs).arguments
    except TypeError:
        bound = dict(enumerate(args)) | kwargs

    safe: dict[str, Any] = {}
    for key, value in bound.items():
        if key == "client":
            continue
        if _SENSITIVE_KEY.search(str(key)):
            safe[str(key)] = "[REDACTED]"
        else:
            safe[str(key)] = _safe_arg_text(value)
    return safe


def gateway_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map helper failures to coded ToolErrors the model can act on."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        cid = new_correlation_id()
        token = correlation_id.set(cid)
        logger.debug(
            "tool_call_start",
            extra={
                "correlation_id": cid,
                "tool": fn.__name__,
                "safe_args": _safe_args(fn, args, kwargs),
            },
        )
        try:
            result = fn(*args, **kwargs)
        except ToolError:
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__},
            )
            raise
        except McpGatewayClientError as exc:
            error = error_from_client(exc)
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__, "error": error.message},
            )
            raise error from exc
        except ValueError as exc:
            message = safe_message(exc)
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__, "error": message},
            )
            raise GatewayAdminMcpError("INVALID_INPUT", message) from exc
        except Exception as exc:  # unexpected bug: keep details server-side only
            logger.exception(
                "tool_call_crash",
                extra={"correlation_id": cid, "tool": fn.__name__},
            )
            raise GatewayAdminMcpError(
                "INTERNAL_ERROR", f"{exc.__class__.__name__}: {safe_message(exc)}"
            ) from exc
        else:
            logger.debug(
                "tool_call_end",
                extra={"correlation_id": cid, "tool": fn.__name__, "success": True},
            )
            return result
        finally:
            correlation_id.reset(token)

    return wrapper


__all__ = [
    "DEFAULT_MAX_ROWS",
    "GatewayAdminMcpError",
    "MAX_ROWS",
    "READ_ONLY",
    "READ_ONLY_MODE",
    "TOKEN_WRITE_SCOPE",
    "WRITE_DESTRUCTIVE",
    "WRITE_SAFE",
    "AdminClient",
    "_CorrelationFilter",
    "configure_secrets",
    "ensure_writes_allowed",
    "error_code_for",
    "error_from_client",
    "gateway_errors",
    "get_client",
    "get_correlation_id",
    "get_max_rows",
    "logger",
    "mcp",
    "new_correlation_id",
    "require_confirm",
    "safe_message",
    "set_client",
    "set_max_rows",
    "set_read_only",
    "set_token_write_scope",
    "writes_enabled",
]
