"""Typed registry of every application configuration key.

The database is the runtime source of truth for configuration. This registry
describes each key's type, validation, section (for the Settings UI), and
whether changing it requires a restart. Defaults are captured from the boot
contract (:mod:`mcp_gateway.config`) so a fresh database can be seeded with the
values an existing deployment already uses; once a row exists, the database
value wins. There is no environment fallback for any application setting.

Secret keys are registered here too, but their values live in ``app_secrets``
(envelope-encrypted) and are never returned by a read API.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcp_gateway.config import settings

ConfigType = Literal["string", "int", "float", "bool", "enum", "string_list"]


@dataclass(frozen=True)
class ConfigSpec:
    key: str
    type: ConfigType
    default: Any
    section: str
    description: str
    secret: bool = False
    restart_required: bool = True
    choices: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    exclusive_minimum: bool = False
    optional: bool = False
    ui_hidden: bool = False

    def validate(self, value: Any) -> Any:
        """Coerce and validate a DB value, raising ValueError on bad input."""
        if self.type == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"true", "1", "yes", "on"}:
                    return True
                if lowered in {"false", "0", "no", "off"}:
                    return False
            raise ValueError(f"{self.key} must be a boolean")
        if self.type == "int":
            if isinstance(value, bool):
                raise ValueError(f"{self.key} must be an integer")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{self.key} must be a finite integer")
            try:
                result = int(value)
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError(f"{self.key} must be an integer") from exc
            if isinstance(value, float) and value != result:
                raise ValueError(f"{self.key} must be an integer")
            if isinstance(value, str) and value.strip() != str(result):
                raise ValueError(f"{self.key} must be an integer")
            return self._check_range(result)
        if self.type == "float":
            if isinstance(value, bool):
                raise ValueError(f"{self.key} must be a number")
            try:
                result = float(value)
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError(f"{self.key} must be a number") from exc
            if not math.isfinite(result):
                raise ValueError(f"{self.key} must be a finite number")
            return self._check_range(result)
        if isinstance(value, str):
            value = value.strip()
        if self.type == "string_list":
            if isinstance(value, str):
                value = [part.strip() for part in value.split(",") if part.strip()]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{self.key} must be a list of strings")
            return value
        if isinstance(value, Path):
            value = str(value)
        if self.optional and value is None:
            # Optional keys are stored as "" and applied to legacy consumers as
            # None; accepting both keeps older rows loadable.
            value = ""
        if not isinstance(value, str):
            raise ValueError(f"{self.key} must be a string")
        if self.choices is not None and value not in self.choices:
            raise ValueError(f"{self.key} must be one of {', '.join(self.choices)}")
        return value

    def _check_range(self, value: float) -> float:
        if self.minimum is not None:
            if self.exclusive_minimum and value <= self.minimum:
                raise ValueError(f"{self.key} must be > {self.minimum:g}")
            if not self.exclusive_minimum and value < self.minimum:
                raise ValueError(f"{self.key} must be >= {self.minimum:g}")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"{self.key} must be <= {self.maximum:g}")
        return value


def _boot(key: str, fallback: Any) -> Any:
    """Read the seed value from the boot contract, if the field exists."""
    return getattr(settings, key, fallback)


_TYPE_FALLBACK: dict[ConfigType, Any] = {
    "string": "",
    "int": 0,
    "float": 0.0,
    "bool": False,
    "enum": "",
    "string_list": [],
}

# Operator/deployment wiring kept in the registry for API and backward
# compatibility, but removed from the Settings UI. These values still load and
# validate normally; only the editor hides them.
UI_HIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "audit_spool_dir",
        "ca_bundle_path",
        "ca_bundle_volume",
        "compose_project",
        "db_retry_base_delay_ms",
        "db_retry_max_attempts",
        "db_retry_max_delay_ms",
        "docker_socket",
        "frontend_mode",
        "host",
        "mcp_env_dir",
        "mcp_gateway_network",
        "port",
        "rbac_cache_ttl",
        "setup_completed",
        "vite_dev_url",
        "web_dist_dir",
    }
)

# Task-oriented Settings sections. Hidden keys never contribute a section, and
# any future visible section lands at the end until added here.
SECTION_ORDER: tuple[str, ...] = (
    "general",
    "authentication",
    "sso-oidc",
    "tools-discovery",
    "mcp-servers",
    "containers-resources",
    "security-approvals",
    "monitoring-audit",
)


def _spec(
    key: str,
    type_: ConfigType,
    section: str,
    description: str,
    *,
    default: Any = ...,
    **kwargs: Any,
) -> ConfigSpec:
    # When no explicit default is given, seed from the boot contract so an
    # upgrade keeps the values the deployment already used.
    resolved = default if default is not ... else _boot(key, _TYPE_FALLBACK[type_])
    if resolved is None:
        resolved = _TYPE_FALLBACK[type_]
    ui_hidden = kwargs.pop("ui_hidden", key in UI_HIDDEN_KEYS)
    return ConfigSpec(
        key=key,
        type=type_,
        default=resolved,
        section=section,
        description=description,
        ui_hidden=ui_hidden,
        **kwargs,
    )


# Entry order within a section follows this registry; section order comes from
# SECTION_ORDER and hidden keys are excluded from both.
CONFIG_SPECS: dict[str, ConfigSpec] = {
    # --- General -----------------------------------------------------------
    "app_name": _spec("app_name", "string", "general", "Application name shown in the UI."),
    "public_base_url": _spec(
        "public_base_url",
        "string",
        "general",
        "Public base URL for agent MCP URLs and OAuth protected-resource metadata.",
    ),
    "log_level": _spec(
        "log_level",
        "enum",
        "general",
        "Logging verbosity.",
        choices=("debug", "info", "warning", "error", "critical"),
    ),
    # Deployment wiring stays in the registry for API compatibility but is
    # hidden from the Settings editor (see UI_HIDDEN_KEYS).
    "host": _spec("host", "string", "general", "Address uvicorn binds to."),
    "port": _spec(
        "port", "int", "general", "Port uvicorn binds to.", minimum=1, maximum=65535
    ),
    "frontend_mode": _spec(
        "frontend_mode",
        "enum",
        "general",
        "How the admin frontend is served.",
        choices=("auto", "dist", "vite"),
    ),
    "vite_dev_url": _spec("vite_dev_url", "string", "general", "Vite dev-server URL."),
    "web_dist_dir": _spec(
        "web_dist_dir", "string", "general", "Path to the built frontend assets."
    ),
    "setup_completed": _spec(
        "setup_completed",
        "bool",
        "general",
        "Whether the first-run setup wizard has been completed.",
        default=False,
        restart_required=False,
    ),
    # --- Authentication ----------------------------------------------------
    "agent_auth_mode": _spec(
        "agent_auth_mode",
        "enum",
        "authentication",
        "How MCP agents authenticate: API keys or OIDC JWTs.",
        choices=("api_key", "oauth2"),
    ),
    "session_cookie_name": _spec(
        "session_cookie_name", "string", "authentication", "Name of the admin session cookie."
    ),
    "session_cookie_secure": _spec(
        "session_cookie_secure", "bool", "authentication", "Require HTTPS for the session cookie."
    ),
    "session_ttl_hours": _spec(
        "session_ttl_hours",
        "int",
        "authentication",
        "Admin/user session lifetime in hours.",
        minimum=1,
    ),
    "agent_key_prefix": _spec(
        "agent_key_prefix", "string", "authentication", "Prefix for generated agent API keys."
    ),
    # --- OIDC --------------------------------------------------------------
    "oidc_issuer_url": _spec(
        "oidc_issuer_url", "string", "sso-oidc", "OIDC issuer URL (required in oauth2 mode)."
    ),
    "oidc_audience": _spec(
        "oidc_audience", "string", "sso-oidc", "Expected audience of agent JWTs."
    ),
    "oidc_role_claim": _spec(
        "oidc_role_claim", "string", "sso-oidc", "JWT claim that contains user roles."
    ),
    "oidc_jwks_cache_ttl": _spec(
        "oidc_jwks_cache_ttl",
        "int",
        "sso-oidc",
        "Seconds to cache the provider's JWKS before refresh.",
        minimum=1,
    ),
    "oidc_ssl_verify": _spec(
        "oidc_ssl_verify", "bool", "sso-oidc", "Verify the OIDC provider's TLS certificate."
    ),
    "oidc_client_id": _spec(
        "oidc_client_id", "string", "sso-oidc", "Pre-registered client ID for the AS facade."
    ),
    "oidc_redirect_uri": _spec(
        "oidc_redirect_uri", "string", "sso-oidc", "OAuth callback URI for admin UI login."
    ),
    "oidc_agent_redirect_uri": _spec(
        "oidc_agent_redirect_uri",
        "string",
        "sso-oidc",
        "Loopback callback URI for MCP clients using the AS facade.",
    ),
    # Grouped with the OIDC settings so it is discoverable there, while still
    # being stored as a write-only secret.
    "oidc_client_secret": _spec(
        "oidc_client_secret",
        "string",
        "sso-oidc",
        "OIDC client secret for confidential clients in the AS facade.",
        secret=True,
    ),
    # --- Cache -------------------------------------------------------------
    "tool_cache_ttl_seconds": _spec(
        "tool_cache_ttl_seconds",
        "int",
        "tools-discovery",
        "Tool-list cache TTL in seconds (0 disables caching).",
        minimum=0,
    ),
    "tool_cache_max_entries": _spec(
        "tool_cache_max_entries",
        "int",
        "tools-discovery",
        "Maximum number of cached tool lists.",
        minimum=1,
    ),
    "rbac_cache_ttl": _spec(
        "rbac_cache_ttl",
        "int",
        "tools-discovery",
        "Grant cache TTL in seconds.",
        default=300,
        minimum=1,
        restart_required=False,
    ),
    # --- Tool exposure -----------------------------------------------------
    "tool_exposure_mode": _spec(
        "tool_exposure_mode",
        "enum",
        "tools-discovery",
        "Global default for how agents discover tools.",
        choices=("full", "search"),
    ),
    "tool_search_strategy": _spec(
        "tool_search_strategy",
        "enum",
        "tools-discovery",
        "Ranking strategy for on-demand tool search.",
        choices=("bm25", "regex"),
    ),
    "tool_search_max_results": _spec(
        "tool_search_max_results",
        "int",
        "tools-discovery",
        "Maximum tools returned per search query.",
        minimum=1,
    ),
    "tool_search_min_tools": _spec(
        "tool_search_min_tools",
        "int",
        "tools-discovery",
        "Enable search mode only when the filtered catalog has at least this many tools.",
        minimum=0,
    ),
    "tool_search_always_visible": _spec(
        "tool_search_always_visible",
        "string",
        "tools-discovery",
        "Comma-separated tool names always advertised in search mode.",
        # ProxySettings/Gatekeeper snapshot this at startup; a hot reload cannot
        # change the advertised tool list.
        restart_required=True,
    ),
    "tool_search_result_format": _spec(
        "tool_search_result_format",
        "enum",
        "tools-discovery",
        "Rendering of search results.",
        choices=("json", "markdown"),
    ),
    # --- MCP runtime -------------------------------------------------------
    "mcp_heartbeat_interval_seconds": _spec(
        "mcp_heartbeat_interval_seconds",
        "float",
        "mcp-servers",
        "Crash-watchdog heartbeat interval in seconds (0 disables).",
        minimum=0,
    ),
    "mcp_heartbeat_timeout_seconds": _spec(
        "mcp_heartbeat_timeout_seconds",
        "float",
        "mcp-servers",
        "Crash-watchdog heartbeat timeout in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "mcp_http_address_mode": _spec(
        "mcp_http_address_mode",
        "enum",
        "mcp-servers",
        "How the gateway addresses containerized HTTP MCPs.",
        choices=("auto", "network", "published"),
    ),
    "mcp_env_delivery": _spec(
        "mcp_env_delivery",
        "enum",
        "mcp-servers",
        "How MCP environment variables are passed to the container runtime.",
        choices=("auto", "env_file", "argv"),
    ),
    "mcp_env_dir": _spec(
        "mcp_env_dir",
        "string",
        "mcp-servers",
        "Directory shared with the Docker daemon for private MCP env files.",
    ),
    "mcp_gateway_network": _spec(
        "mcp_gateway_network", "string", "mcp-servers", "Docker network shared with HTTP MCPs."
    ),
    "ca_bundle_volume": _spec(
        "ca_bundle_volume",
        "string",
        "mcp-servers",
        "Named volume holding the trusted CA bundle (takes precedence over path).",
        optional=True,
    ),
    "ca_bundle_path": _spec(
        "ca_bundle_path",
        "string",
        "mcp-servers",
        "Host path of the PEM CA bundle for bare-metal deployments.",
        optional=True,
    ),
    "mcp_http_connect_timeout_seconds": _spec(
        "mcp_http_connect_timeout_seconds",
        "float",
        "mcp-servers",
        "Startup budget for an HTTP MCP in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "mcp_http_probe_interval_seconds": _spec(
        "mcp_http_probe_interval_seconds",
        "float",
        "mcp-servers",
        "Interval between HTTP MCP startup probes in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "mcp_http_request_timeout_seconds": _spec(
        "mcp_http_request_timeout_seconds",
        "float",
        "mcp-servers",
        "Per-request timeout for the HTTP MCP client in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "mcp_http_sse_read_timeout_seconds": _spec(
        "mcp_http_sse_read_timeout_seconds",
        "float",
        "mcp-servers",
        "Read timeout for HTTP MCP SSE streams in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "docker_socket": _spec(
        "docker_socket", "string", "mcp-servers", "Docker daemon socket or TCP endpoint."
    ),
    "docker_cli_timeout_seconds": _spec(
        "docker_cli_timeout_seconds",
        "float",
        "containers-resources",
        "Maximum duration of one container-runtime CLI call in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "compose_project": _spec(
        "compose_project",
        "string",
        "mcp-servers",
        "Compose project label for spawned MCP containers (empty disables).",
        optional=True,
    ),
    "docker_default_pull_policy": _spec(
        "docker_default_pull_policy",
        "enum",
        "containers-resources",
        "When to pull MCP images.",
        choices=("missing", "always", "never"),
    ),
    "docker_default_network": _spec(
        "docker_default_network",
        "string",
        "containers-resources",
        "Default Docker network for MCP containers.",
    ),
    "container_runtime": _spec(
        "container_runtime",
        "enum",
        "containers-resources",
        "Container runtime backend.",
        choices=("auto", "docker", "podman"),
    ),
    "mcp_memory_limit_mb": _spec(
        "mcp_memory_limit_mb",
        "int",
        "containers-resources",
        "Memory limit per MCP container in MB (0 disables).",
        minimum=0,
    ),
    "mcp_cpus_limit": _spec(
        "mcp_cpus_limit",
        "float",
        "containers-resources",
        "CPU limit per MCP container (0 disables).",
        minimum=0,
    ),
    "mcp_pids_limit": _spec(
        "mcp_pids_limit",
        "int",
        "containers-resources",
        "Process limit per MCP container (0 disables).",
        minimum=0,
    ),
    "mcp_container_stop_timeout_seconds": _spec(
        "mcp_container_stop_timeout_seconds",
        "int",
        "containers-resources",
        "Grace period before Docker kills a stopping MCP container.",
        minimum=0,
        exclusive_minimum=True,
    ),
    # --- Database retry tuning (hidden from the Settings UI) ---------------
    "db_retry_max_attempts": _spec(
        "db_retry_max_attempts",
        "int",
        "runtime",
        "Maximum retries for transient database errors.",
        default=3,
        minimum=1,
        restart_required=False,
    ),
    "db_retry_base_delay_ms": _spec(
        "db_retry_base_delay_ms",
        "int",
        "runtime",
        "Base backoff delay for database retries in milliseconds.",
        default=100,
        minimum=1,
        restart_required=False,
    ),
    "db_retry_max_delay_ms": _spec(
        "db_retry_max_delay_ms",
        "int",
        "runtime",
        "Maximum backoff delay for database retries in milliseconds.",
        default=5000,
        minimum=1,
        restart_required=False,
    ),
    # --- Security & approvals ---------------------------------------------
    "max_request_size_mb": _spec(
        "max_request_size_mb",
        "int",
        "security-approvals",
        "Maximum HTTP request body size in MB.",
        minimum=1,
    ),
    "allowed_origins": _spec(
        "allowed_origins",
        "string_list",
        "security-approvals",
        "Allowed browser Origins for MCP calls.",
    ),
    "allowed_hosts": _spec(
        "allowed_hosts",
        "string_list",
        "security-approvals",
        "Allowed Host headers for MCP calls.",
    ),
    "trusted_proxies": _spec(
        "trusted_proxies",
        "string",
        "security-approvals",
        "Comma-separated proxy CIDRs whose X-Forwarded-For header is trusted.",
    ),
    "hitl_timeout_seconds": _spec(
        "hitl_timeout_seconds",
        "float",
        "security-approvals",
        "How long a tool call waits for HITL approval in seconds.",
        minimum=0,
        exclusive_minimum=True,
    ),
    "approval_secret": _spec(
        "approval_secret",
        "string",
        "security-approvals",
        "HMAC key for one-time HITL approval decision links. Generated if empty.",
        secret=True,
    ),
    "webhook_secret": _spec(
        "webhook_secret",
        "string",
        "security-approvals",
        "HMAC key for signed outbound HITL webhooks. Empty disables signing.",
        secret=True,
    ),
    # --- Audit & observability --------------------------------------------
    "clickhouse_url": _spec(
        "clickhouse_url",
        "string",
        "monitoring-audit",
        "ClickHouse HTTP endpoint for audit logs.",
    ),
    "clickhouse_database": _spec(
        "clickhouse_database",
        "string",
        "monitoring-audit",
        "ClickHouse database for audit logs.",
    ),
    "audit_spool_dir": _spec(
        "audit_spool_dir",
        "string",
        "audit",
        "Directory for fail-open audit spool files (empty uses the OS temp dir).",
    ),
    "environment": _spec(
        "environment",
        "string",
        "monitoring-audit",
        "Environment label attached to traces and metrics.",
    ),
    "otel_exporter_otlp_endpoint": _spec(
        "otel_exporter_otlp_endpoint",
        "string",
        "monitoring-audit",
        "OTLP exporter endpoint. Empty disables trace export (no console exporter).",
    ),
    "otel_exporter_otlp_protocol": _spec(
        "otel_exporter_otlp_protocol",
        "enum",
        "monitoring-audit",
        "OTLP transport protocol.",
        choices=("grpc", "http"),
    ),
}


SECRET_KEYS: frozenset[str] = frozenset(k for k, s in CONFIG_SPECS.items() if s.secret)


def spec_for(key: str) -> ConfigSpec | None:
    return CONFIG_SPECS.get(key)


def sections() -> list[str]:
    visible = {spec.section for spec in CONFIG_SPECS.values() if not spec.ui_hidden}
    ordered = [section for section in SECTION_ORDER if section in visible]
    return ordered + sorted(visible.difference(SECTION_ORDER))
