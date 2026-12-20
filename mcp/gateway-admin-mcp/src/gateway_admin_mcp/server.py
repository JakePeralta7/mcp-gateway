"""gateway-admin-mcp entrypoint: settings, wiring, logging and stdio startup.

Configuration is environment-only (never the database, never ``import app``):
a single mcp-gateway HTTP client serves the process. Read tools register at
import; write tools register only after settings load and only when the
operator disabled read-only mode *and* declared a write-scope token.
"""

from __future__ import annotations

import logging
import math
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from mcp_gateway_client import McpGatewayClient
from mcp_gateway_client.transport import MAX_TIMEOUT_SECONDS, Timeout
from pydantic import SecretStr

from gateway_admin_mcp import runtime
from gateway_admin_mcp._version import __version__
from gateway_admin_mcp.plugins import consumer_plugins

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_ROWS = runtime.DEFAULT_MAX_ROWS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """Validated process configuration."""

    url: str
    api_token: SecretStr = field(repr=False)
    timeout: float = _DEFAULT_TIMEOUT
    read_only: bool = True
    token_write_scope: bool = False
    max_rows: int = _DEFAULT_MAX_ROWS
    allow_insecure_http: bool = False
    allow_private_network: bool = False

    @property
    def writes_enabled(self) -> bool:
        """Writes need both a non-read-only process and a declared write scope."""
        return not self.read_only and self.token_write_scope


def env_bool(name: str, env: Mapping[str, str], default: bool) -> bool:
    """Parse a boolean environment variable, failing closed on bad input."""
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise RuntimeError(f"Invalid boolean for {name}: {raw!r} (use true/false/1/0/yes/no/off)")


def _env_int(name: str, raw: str, *, minimum: int) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"Invalid {name}: {raw!r}") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}: {value!r}")
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate settings from a mapping (defaults to os.environ)."""
    env = os.environ if env is None else env

    url = env.get("MCP_GATEWAY_URL", "").strip()
    token = env.get("MCP_GATEWAY_API_TOKEN", "").strip()
    if not url:
        raise RuntimeError("MCP_GATEWAY_URL is required")
    if not token:
        raise RuntimeError("MCP_GATEWAY_API_TOKEN is required")

    timeout_raw = env.get("MCP_GATEWAY_TIMEOUT", "").strip()
    try:
        timeout = float(timeout_raw) if timeout_raw else _DEFAULT_TIMEOUT
    except ValueError:
        raise RuntimeError(f"Invalid MCP_GATEWAY_TIMEOUT: {timeout_raw!r}") from None
    if not math.isfinite(timeout):
        raise RuntimeError(f"MCP_GATEWAY_TIMEOUT must be finite: {timeout!r}")
    if timeout <= 0:
        raise RuntimeError(f"MCP_GATEWAY_TIMEOUT must be positive: {timeout!r}")
    if timeout > MAX_TIMEOUT_SECONDS:
        raise RuntimeError(f"MCP_GATEWAY_TIMEOUT must be <= {MAX_TIMEOUT_SECONDS:g}: {timeout!r}")

    max_rows_raw = env.get("MCP_GATEWAY_MAX_ROWS", "").strip()
    max_rows = (
        _env_int("MCP_GATEWAY_MAX_ROWS", max_rows_raw, minimum=1)
        if max_rows_raw
        else _DEFAULT_MAX_ROWS
    )

    return Settings(
        url=url.rstrip("/"),
        api_token=SecretStr(token),
        timeout=timeout,
        # Secure by default: unset MCP_GATEWAY_READ_ONLY means read-only;
        # writes require an explicit MCP_GATEWAY_READ_ONLY=false.
        read_only=env_bool("MCP_GATEWAY_READ_ONLY", env, True),
        # Fail closed: no public endpoint reports the token's scopes, so the
        # operator must declare write scope explicitly (hub ADR 0022).
        token_write_scope=env_bool("MCP_GATEWAY_TOKEN_WRITE_SCOPE", env, False),
        max_rows=max_rows,
        allow_insecure_http=env_bool("MCP_GATEWAY_ALLOW_INSECURE_HTTP", env, False),
        allow_private_network=env_bool("MCP_GATEWAY_ALLOW_PRIVATE_NETWORK", env, False),
    )


def create_client(settings: Settings) -> McpGatewayClient:
    """Build the production gateway client from validated settings."""
    return McpGatewayClient(
        base_url=settings.url,
        token=settings.api_token,
        timeout=Timeout(read=settings.timeout, write=settings.timeout),
        plugins=consumer_plugins(),
        allow_insecure_http=settings.allow_insecure_http,
        allow_private_network=settings.allow_private_network,
    )


def register_helpers(settings: Settings) -> None:
    """Apply runtime flags and register write tools only when enabled.

    Read tools register when ``gateway_admin_mcp.helpers`` is imported. This
    function is deliberately separate from module import so the environment
    takes effect before any write tool reaches the MCP registry.
    """
    runtime.set_read_only(settings.read_only)
    runtime.set_token_write_scope(settings.token_write_scope)
    runtime.set_max_rows(settings.max_rows)
    if settings.writes_enabled:
        from gateway_admin_mcp import helpers

        helpers.register_writes()
    elif not settings.read_only:
        logger.warning(
            "write_scope_not_declared",
            extra={
                "correlation_id": "init",
                "detail": (
                    "MCP_GATEWAY_READ_ONLY=false but MCP_GATEWAY_TOKEN_WRITE_SCOPE is not"
                    " true; write tools stay unregistered (fail closed)"
                ),
            },
        )


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(runtime._CorrelationFilter())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s",
        handlers=[handler],
    )


def main() -> None:
    """Wire the client and run the stdio MCP server."""
    settings = load_settings()
    runtime.configure_secrets([settings.api_token.get_secret_value()])
    _configure_logging()
    runtime.set_client(create_client(settings))
    register_helpers(settings)

    logger.info(
        "server_start",
        extra={
            "correlation_id": "init",
            "version": __version__,
            "read_only": settings.read_only,
            "writes_enabled": settings.writes_enabled,
            "max_rows": settings.max_rows,
            "url": settings.url,
        },
    )
    runtime.mcp.run(transport="stdio")


# Importing the helper package registers every read tool (and defines the
# write-tool registration functions). It imports runtime, not this module, so
# there is no import cycle.
from gateway_admin_mcp import helpers  # noqa: E402,F401

if __name__ == "__main__":
    main()
