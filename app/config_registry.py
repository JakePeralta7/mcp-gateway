"""Typed registry of every application configuration key.

The database is the runtime source of truth for configuration. This registry
describes each key's type, validation, section (for the Settings UI), UI
metadata, and whether changing it requires a restart. Defaults are literal here
so the registry is importable without bootstrap env or a database; once a
row exists, the database value wins. There is no environment fallback for any
application setting.

Secret keys are registered here too, but their values live in ``app_secrets``
(envelope-encrypted) and are never returned by a read API.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

ConfigType = Literal["string", "int", "float", "bool", "enum", "string_list"]

# Seed defaults are declared here, not read from ``Settings`` at import time.
# This keeps the registry service-free and makes every default a reviewable fact.
STATIC_DEFAULTS: dict[str, Any] = {
    "app_name": "mcp-gateway",
    "public_base_url": "",
    "log_level": "info",
    "host": "127.0.0.1",
    "port": 8000,
    "frontend_mode": "auto",
    "vite_dev_url": "http://localhost:5173",
    "web_dist_dir": "web/dist",
    "setup_completed": False,
    "agent_auth_mode": "api_key",
    "session_cookie_name": "mcp_admin_session",
    "session_cookie_secure": False,
    "session_ttl_hours": 12,
    "agent_key_prefix": "mcpk_",
    "oidc_issuer_url": "",
    "oidc_audience": "mcp-gateway",
    "oidc_role_claim": "groups",
    "oidc_allowed_groups": [],
    "oidc_jwks_cache_ttl": 3600,
    "oidc_ssl_verify": True,
    "oidc_client_id": "",
    "oidc_redirect_uri": "",
    "oidc_agent_redirect_uri": "",
    "oidc_client_secret": "",
    "tool_cache_ttl_seconds": 3600,
    "tool_cache_max_entries": 10_000,
    "rbac_cache_ttl": 30,
    "agent_tool_calls_per_minute": 0,
    "tool_exposure_mode": "full",
    "tool_search_strategy": "bm25",
    "tool_search_max_results": 5,
    "tool_search_min_tools": 0,
    "tool_search_always_visible": "",
    "tool_search_result_format": "json",
    "mcp_heartbeat_interval_seconds": 15.0,
    "mcp_heartbeat_timeout_seconds": 5.0,
    "mcp_http_address_mode": "auto",
    "mcp_env_delivery": "auto",
    "mcp_env_dir": "/var/lib/mcp-gateway/env",
    "mcp_gateway_network": "mcp-gateway-net",
    "mcp_egress_network": "mcp-egress-net",
    "mcp_proxied_network": "mcp-proxied-egress-net",
    "ca_bundle_volume": "",
    "ca_bundle_path": "",
    "mcp_http_connect_timeout_seconds": 60.0,
    "mcp_http_probe_interval_seconds": 0.5,
    "mcp_http_request_timeout_seconds": 30.0,
    "mcp_http_sse_read_timeout_seconds": 300.0,
    "docker_socket": "/var/run/docker.sock",
    "docker_cli_timeout_seconds": 30.0,
    "compose_project": "",
    "docker_default_pull_policy": "missing",
    "container_runtime": "auto",
    "mcp_memory_limit_mb": 512,
    "mcp_cpus_limit": 1.0,
    "mcp_pids_limit": 256,
    "mcp_container_stop_timeout_seconds": 10,
    "db_retry_max_attempts": 3,
    "db_retry_base_delay_ms": 100,
    "db_retry_max_delay_ms": 5000,
    "db_pool_size": 5,
    "db_max_overflow": 5,
    "db_pool_recycle_seconds": 3600,
    "db_pool_timeout_seconds": 30,
    "db_statement_timeout_ms": 60000,
    "max_request_size_mb": 50,
    "allowed_origins": [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    "allowed_hosts": [
        "localhost",
        "127.0.0.1",
        "::1",
        "localhost:8000",
        "127.0.0.1:8000",
        "testserver",
    ],
    "trusted_proxies": "",
    "hitl_timeout_seconds": 300.0,
    "approval_secret": "",
    "csrf_secret": "",
    "webhook_secret": "",
    "clickhouse_url": "http://clickhouse:8123",
    "clickhouse_database": "gateway",
    "clickhouse_user": "",
    "clickhouse_password": "",
    "clickhouse_bootstrap_user": "",
    "clickhouse_bootstrap_password": "",
    "clickhouse_writer_user": "",
    "clickhouse_writer_password": "",
    "clickhouse_reader_user": "",
    "clickhouse_reader_password": "",
    "audit_spool_dir": "/var/lib/mcp-gateway/spool",
    "audit_spool_max_mb": 100,
    "audit_retention_days": 90,
    "audit_arguments_mode": "full",
    "approval_retention_days": 90,
    "connection_event_retention_days": 90,
    "catalog_revision_retention": 5,
    "skills_sync_poll_seconds": 60,
    "skills_sync_default_interval": 3600,
    "skills_sync_min_interval": 300,
    "skills_sync_max_repo_bytes": 33554432,
    "skills_sync_max_skills": 256,
    "skills_sync_fetch_timeout_seconds": 300,
    "skills_sync_allowed_hosts": [],
    "skills_sync_revision_retention": 20,
    "skills_sync_auto_apply_default": False,
    "environment": "development",
    "otel_exporter_otlp_endpoint": "",
    "otel_exporter_otlp_protocol": "grpc",
}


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
    # UI metadata is owned here so new keys render without frontend edits.
    label: str = ""
    order: int = 0
    wizard_group: str | None = None
    visible_when: dict[str, str] | None = None
    # Settings-page grouping metadata (see SECTION_UI_GROUPS).
    ui_group: str | None = None
    ui_group_label: str | None = None
    ui_group_order: int = 0
    advanced: bool = False
    # Single-field validators used by both DB writes and Settings construction.
    case_insensitive: bool = False
    allow_custom: bool = False
    http_url: bool = False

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
                float_result = float(value)
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError(f"{self.key} must be a number") from exc
            if not math.isfinite(float_result):
                raise ValueError(f"{self.key} must be a finite number")
            return self._check_range(float_result)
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
        if self.type == "enum" and self.case_insensitive:
            value = value.lower()
        if self.choices is not None and value not in self.choices:
            if not self.allow_custom or not value or any(ch.isspace() for ch in value):
                choices = ", ".join(self.choices)
                suffix = " or a valid custom name" if self.allow_custom else ""
                raise ValueError(f"{self.key} must be one of {choices}{suffix}, got {value!r}")
        if self.http_url and value and not value.startswith(("http://", "https://")):
            raise ValueError(f"{self.key} must be an http(s) URL, got {value!r}")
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
    """Return the declared seed default without importing runtime ``Settings``."""
    return STATIC_DEFAULTS.get(key, fallback)


_ACRONYMS = {
    "oidc": "OIDC",
    "mcp": "MCP",
    "db": "DB",
    "url": "URL",
    "ttl": "TTL",
    "http": "HTTP",
    "sse": "SSE",
    "api": "API",
}


def _label_for(key: str) -> str:
    words = []
    for word in key.split("_"):
        words.append(_ACRONYMS.get(word, word.capitalize()))
    return " ".join(words)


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
# validate normally; only the editor hides them. Everything else (including
# ordinary runtime tuning such as rbac_cache_ttl and the db_retry_* knobs) is
# UI-owned; the deployment-only list is documented in
# docs/content/operations/configuration.md.
UI_HIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "audit_spool_dir",
        "ca_bundle_path",
        "ca_bundle_volume",
        "compose_project",
        "db_max_overflow",
        "db_pool_recycle_seconds",
        "db_pool_size",
        "db_pool_timeout_seconds",
        "db_statement_timeout_ms",
        "docker_socket",
        "frontend_mode",
        "host",
        "mcp_env_dir",
        "mcp_gateway_network",
        "mcp_egress_network",
        "mcp_proxied_network",
        "port",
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
    "skills-sync",
    "mcp-servers",
    "containers-resources",
    "database",
    "security-approvals",
    "monitoring-audit",
)

SECTION_LABELS: dict[str, str] = {
    "general": "General",
    "authentication": "Authentication",
    "sso-oidc": "SSO / OIDC",
    "tools-discovery": "Tools & discovery",
    "skills-sync": "Skills sync",
    "mcp-servers": "MCP servers",
    "containers-resources": "Containers & resources",
    "database": "Database",
    "security-approvals": "Security & approvals",
    "monitoring-audit": "Monitoring & audit",
}


def section_labels() -> dict[str, str]:
    """Labels for every visible Settings section, keyed by section slug."""
    return {section: SECTION_LABELS.get(section, section) for section in SECTION_ORDER}


@dataclass(frozen=True)
class UiGroupSpec:
    """One titled Settings card inside a section.

    ``advanced`` groups are collapsed behind a labelled disclosure in the UI;
    they must never hold fields the active mode requires, i.e. keys enforced by
    ``validate_config_snapshot``. A mere ``visible_when`` condition is not
    mode-required: the UI keeps conditional fields discoverable with a note.
    """

    id: str
    label: str
    keys: tuple[str, ...]
    advanced: bool = False


# Settings is one flat navigation level: each section page is split into a few
# titled groups instead of nested tabs. Every visible key belongs to exactly
# one group here; the sidebar order and section routes are unaffected.
SECTION_UI_GROUPS: dict[str, tuple[UiGroupSpec, ...]] = {
    "general": (UiGroupSpec("basics", "Basics", ("app_name", "public_base_url", "log_level")),),
    "authentication": (
        UiGroupSpec(
            "session",
            "Session & sign-in",
            ("agent_auth_mode", "session_ttl_hours", "session_cookie_secure"),
        ),
        UiGroupSpec(
            "cookie-key",
            "Cookie & key details",
            ("session_cookie_name", "agent_key_prefix"),
            advanced=True,
        ),
        UiGroupSpec("secrets", "Secrets", ("csrf_secret",)),
    ),
    "sso-oidc": (
        UiGroupSpec(
            "provider",
            "Provider connection",
            ("oidc_issuer_url", "oidc_client_id", "oidc_redirect_uri"),
        ),
        UiGroupSpec(
            "access",
            "Access control",
            ("oidc_role_claim", "oidc_allowed_groups", "oidc_audience"),
        ),
        # Required in oauth2 mode, so it stays a conditional (auto-opening)
        # group rather than an advanced disclosure.
        UiGroupSpec("agent-facade", "Agent facade", ("oidc_agent_redirect_uri",)),
        UiGroupSpec("tuning", "Tuning", ("oidc_jwks_cache_ttl", "oidc_ssl_verify"), advanced=True),
        UiGroupSpec("secrets", "Secrets", ("oidc_client_secret",)),
    ),
    "tools-discovery": (
        UiGroupSpec(
            "search",
            "Exposure & search",
            (
                "tool_exposure_mode",
                "tool_search_strategy",
                "tool_search_max_results",
                "tool_search_result_format",
            ),
        ),
        UiGroupSpec(
            "search-tuning",
            "Search tuning",
            ("tool_search_min_tools", "tool_search_always_visible", "rbac_cache_ttl"),
            advanced=True,
        ),
        UiGroupSpec(
            "tool-cache",
            "Tool result cache",
            ("tool_cache_ttl_seconds", "tool_cache_max_entries"),
            advanced=True,
        ),
    ),
    "skills-sync": (
        UiGroupSpec(
            "sources",
            "Sources & policy",
            ("skills_sync_allowed_hosts", "skills_sync_auto_apply_default"),
        ),
        UiGroupSpec(
            "schedule",
            "Schedule",
            (
                "skills_sync_poll_seconds",
                "skills_sync_default_interval",
                "skills_sync_min_interval",
            ),
            advanced=True,
        ),
        UiGroupSpec(
            "limits",
            "Limits & retention",
            (
                "skills_sync_fetch_timeout_seconds",
                "skills_sync_max_repo_bytes",
                "skills_sync_max_skills",
                "skills_sync_revision_retention",
            ),
            advanced=True,
        ),
    ),
    "mcp-servers": (
        UiGroupSpec("runtime", "Runtime", ("mcp_http_address_mode", "mcp_env_delivery")),
        UiGroupSpec(
            "http-timeouts",
            "HTTP timeouts",
            (
                "mcp_http_connect_timeout_seconds",
                "mcp_http_probe_interval_seconds",
                "mcp_http_request_timeout_seconds",
                "mcp_http_sse_read_timeout_seconds",
            ),
            advanced=True,
        ),
        UiGroupSpec(
            "watchdog",
            "Watchdog",
            ("mcp_heartbeat_interval_seconds", "mcp_heartbeat_timeout_seconds"),
            advanced=True,
        ),
        UiGroupSpec(
            "retention",
            "Retention",
            ("connection_event_retention_days", "catalog_revision_retention"),
            advanced=True,
        ),
    ),
    "containers-resources": (
        UiGroupSpec("runtime", "Runtime", ("container_runtime", "docker_default_pull_policy")),
        UiGroupSpec("limits", "Per-MCP limits", ("mcp_memory_limit_mb", "mcp_cpus_limit")),
        UiGroupSpec(
            "advanced-limits",
            "Advanced limits",
            ("mcp_pids_limit", "mcp_container_stop_timeout_seconds", "docker_cli_timeout_seconds"),
            advanced=True,
        ),
    ),
    "database": (
        UiGroupSpec(
            "retry",
            "Retry policy",
            ("db_retry_max_attempts", "db_retry_base_delay_ms", "db_retry_max_delay_ms"),
        ),
    ),
    "security-approvals": (
        UiGroupSpec("approvals", "Approvals", ("hitl_timeout_seconds", "approval_retention_days")),
        UiGroupSpec(
            "request-limits",
            "Request limits",
            ("max_request_size_mb", "agent_tool_calls_per_minute"),
        ),
        UiGroupSpec(
            "network-trust",
            "Network trust",
            ("allowed_origins", "allowed_hosts", "trusted_proxies"),
            advanced=True,
        ),
        UiGroupSpec("secrets", "Secrets", ("approval_secret", "webhook_secret")),
    ),
    "monitoring-audit": (
        UiGroupSpec(
            "audit-storage",
            "Audit storage",
            ("clickhouse_url", "clickhouse_database", "clickhouse_user"),
        ),
        UiGroupSpec(
            "audit-behaviour",
            "Audit behaviour",
            ("audit_retention_days", "audit_arguments_mode", "audit_spool_max_mb"),
        ),
        UiGroupSpec(
            "clickhouse-access",
            "ClickHouse access",
            ("clickhouse_bootstrap_user", "clickhouse_writer_user", "clickhouse_reader_user"),
            advanced=True,
        ),
        UiGroupSpec(
            "clickhouse-secrets",
            "ClickHouse secrets",
            (
                "clickhouse_password",
                "clickhouse_bootstrap_password",
                "clickhouse_writer_password",
                "clickhouse_reader_password",
            ),
        ),
        UiGroupSpec(
            "observability",
            "Observability",
            ("environment", "otel_exporter_otlp_endpoint", "otel_exporter_otlp_protocol"),
            advanced=True,
        ),
    ),
}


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
    label = kwargs.pop("label", _label_for(key))
    return ConfigSpec(
        key=key,
        type=type_,
        default=resolved,
        section=section,
        description=description,
        ui_hidden=ui_hidden,
        label=label,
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
    "port": _spec("port", "int", "general", "Port uvicorn binds to.", minimum=1, maximum=65535),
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
        "session_cookie_secure",
        "bool",
        "authentication",
        "Require HTTPS for the session cookie. Must be true when public_base_url uses HTTPS.",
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
        "oidc_audience",
        "string",
        "sso-oidc",
        "Expected audience of agent JWTs. In AS-facade mode the client id is accepted too.",
    ),
    "oidc_role_claim": _spec(
        "oidc_role_claim",
        "string",
        "sso-oidc",
        "OIDC claim carrying group memberships for the human-login gate.",
    ),
    "oidc_allowed_groups": _spec(
        "oidc_allowed_groups",
        "string_list",
        "sso-oidc",
        "Issuer groups allowed to sign in via OIDC; empty fails human OIDC login closed.",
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
        "Tool-call result cache TTL in seconds (0 disables caching).",
        minimum=0,
    ),
    "tool_cache_max_entries": _spec(
        "tool_cache_max_entries",
        "int",
        "tools-discovery",
        "Maximum number of cached tool-call results.",
        minimum=1,
    ),
    "rbac_cache_ttl": _spec(
        "rbac_cache_ttl",
        "int",
        "tools-discovery",
        "Grant cache TTL in seconds. Policy/agent changes invalidate other "
        "replicas immediately via NOTIFY; this TTL is the backstop if a "
        "notification is missed.",
        default=30,
        minimum=1,
        restart_required=False,
        label="RBAC cache TTL",
    ),
    "agent_tool_calls_per_minute": _spec(
        "agent_tool_calls_per_minute",
        "int",
        "security-approvals",
        "Maximum tool calls per agent per minute, counted in Postgres across "
        "all replicas (0 = unlimited). Over-limit calls are denied before "
        "HITL/cache and audited as tool_call_denied (reason quota_exceeded).",
        minimum=0,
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
    "mcp_egress_network": _spec(
        "mcp_egress_network",
        "string",
        "mcp-servers",
        "Docker network for egress-tier MCPs with outbound egress only "
        "(no gateway-app attachment; T24a).",
    ),
    "mcp_proxied_network": _spec(
        "mcp_proxied_network",
        "string",
        "mcp-servers",
        "Internal Docker network for proxied-egress MCPs; outbound only via "
        "the egress-proxy allowlist service (no gateway-app attachment; T24b).",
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
    # --- Database retry tuning (Settings → Database, hot-reloaded) ---------
    "db_retry_max_attempts": _spec(
        "db_retry_max_attempts",
        "int",
        "database",
        "Maximum retries for transient database errors.",
        default=3,
        minimum=1,
        restart_required=False,
        label="DB retry max attempts",
    ),
    "db_retry_base_delay_ms": _spec(
        "db_retry_base_delay_ms",
        "int",
        "database",
        "Base backoff delay for database retries in milliseconds.",
        default=100,
        minimum=1,
        restart_required=False,
        label="DB retry base delay (ms)",
    ),
    "db_retry_max_delay_ms": _spec(
        "db_retry_max_delay_ms",
        "int",
        "database",
        "Maximum backoff delay for database retries in milliseconds.",
        default=5000,
        minimum=1,
        restart_required=False,
        label="DB retry max delay (ms)",
    ),
    # --- Database pool tuning (deployment wiring, hidden) -------------------
    "db_pool_size": _spec(
        "db_pool_size",
        "int",
        "runtime",
        "Steady-state connections in the main Postgres pool (LISTEN "
        "connections use dedicated engines and do not count).",
        default=5,
        minimum=1,
        maximum=200,
    ),
    "db_max_overflow": _spec(
        "db_max_overflow",
        "int",
        "runtime",
        "Extra connections the main Postgres pool may open beyond db_pool_size.",
        default=5,
        minimum=0,
        maximum=200,
    ),
    "db_pool_recycle_seconds": _spec(
        "db_pool_recycle_seconds",
        "int",
        "runtime",
        "Seconds before a pooled Postgres connection is recycled "
        "(-1 = never; the pre-existing persisted value on older installs). "
        "A finite value bounds connection age across a Postgres failover.",
        default=3600,
        minimum=-1,
        maximum=86400,
    ),
    "db_pool_timeout_seconds": _spec(
        "db_pool_timeout_seconds",
        "int",
        "runtime",
        "Seconds a borrower waits for a pooled Postgres connection before "
        "failing fast instead of queueing unboundedly when Postgres is "
        "saturated (pool_timeout).",
        default=30,
        minimum=1,
        maximum=600,
    ),
    "db_statement_timeout_ms": _spec(
        "db_statement_timeout_ms",
        "int",
        "runtime",
        "Per-connection Postgres statement_timeout in milliseconds for the "
        "main pool (0 disables; always transmitted including 0, so a "
        "server-global default cannot re-enable it). LISTEN and migration "
        "connections always run with 0.",
        default=60000,
        minimum=0,
        maximum=3600000,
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
    "csrf_secret": _spec(
        "csrf_secret",
        "string",
        "authentication",
        "HMAC key for session-bound CSRF tokens. Generated if empty; rotating it "
        "invalidates outstanding CSRF tokens.",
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
    "clickhouse_user": _spec(
        "clickhouse_user",
        "string",
        "monitoring-audit",
        "ClickHouse user for audit logs (empty uses the server default user).",
    ),
    # Grouped with the audit settings so it is discoverable there, while still
    # being stored write-only as a secret (like oidc_client_secret).
    "clickhouse_password": _spec(
        "clickhouse_password",
        "string",
        "monitoring-audit",
        "ClickHouse password for audit logs (empty for a passwordless user).",
        secret=True,
    ),
    "clickhouse_bootstrap_user": _spec(
        "clickhouse_bootstrap_user",
        "string",
        "monitoring-audit",
        "ClickHouse bootstrap user (CREATE DATABASE/TABLE + TTL ALTER at "
        "schema ensure). Empty falls back to clickhouse_user.",
    ),
    "clickhouse_bootstrap_password": _spec(
        "clickhouse_bootstrap_password",
        "string",
        "monitoring-audit",
        "ClickHouse bootstrap password. Empty falls back to "
        "clickhouse_password only when clickhouse_bootstrap_user is also "
        "empty; a named bootstrap user never borrows the legacy password.",
        secret=True,
    ),
    "clickhouse_writer_user": _spec(
        "clickhouse_writer_user",
        "string",
        "monitoring-audit",
        "ClickHouse writer user (audit INSERTs, spool replay, and the "
        "dedupe SELECT on the write path). Empty falls back to "
        "clickhouse_user.",
    ),
    "clickhouse_writer_password": _spec(
        "clickhouse_writer_password",
        "string",
        "monitoring-audit",
        "ClickHouse writer password. Empty falls back to "
        "clickhouse_password only when clickhouse_writer_user is also "
        "empty; a named writer user never borrows the legacy password.",
        secret=True,
    ),
    "clickhouse_reader_user": _spec(
        "clickhouse_reader_user",
        "string",
        "monitoring-audit",
        "ClickHouse reader user (admin audit viewer queries). Empty falls back to clickhouse_user.",
    ),
    "clickhouse_reader_password": _spec(
        "clickhouse_reader_password",
        "string",
        "monitoring-audit",
        "ClickHouse reader password. Empty falls back to "
        "clickhouse_password only when clickhouse_reader_user is also "
        "empty; a named reader user never borrows the legacy password.",
        secret=True,
    ),
    "audit_spool_dir": _spec(
        "audit_spool_dir",
        "string",
        "audit",
        "Directory for fail-open audit spool files (empty uses the OS temp dir).",
    ),
    "audit_spool_max_mb": _spec(
        "audit_spool_max_mb",
        "int",
        "monitoring-audit",
        "Max audit spool size in MiB per replica (default 100; 0 = "
        "unbounded, a deliberate opt-out). Beyond the cap the "
        "oldest spooled rows are dropped (loud log + metric) so a long "
        "ClickHouse outage cannot fill the disk; dropping is data loss. "
        "The .dead quarantine file shares this budget and is dropped first.",
        minimum=0,
    ),
    "audit_retention_days": _spec(
        "audit_retention_days",
        "int",
        "monitoring-audit",
        "Days to retain ClickHouse audit rows (default 90; 0 = forever, a "
        "deliberate opt-out). Applied as a table TTL at schema ensure on "
        "startup; returning to 0 does not remove an existing TTL (manual "
        "ALTER TABLE audit_logs REMOVE TTL required).",
        minimum=0,
    ),
    "audit_arguments_mode": _spec(
        "audit_arguments_mode",
        "enum",
        "monitoring-audit",
        "What tool_call audit rows store for arguments: full values (the D7 "
        "default; may include secrets/PII, bounded by audit_retention_days), "
        "or only argument keys plus their hash (keys_hash).",
        choices=("full", "keys_hash"),
    ),
    "approval_retention_days": _spec(
        "approval_retention_days",
        "int",
        "security-approvals",
        "Days after a decided approval before its stored arguments are purged "
        "(default 90; 0 = keep arguments indefinitely; pending approvals are "
        "never purged).",
        minimum=0,
        restart_required=False,
    ),
    "connection_event_retention_days": _spec(
        "connection_event_retention_days",
        "int",
        "mcp-servers",
        "Days to retain MCP connection events (default 90; 0 = forever). "
        "Older rows are deleted by the periodic retention sweep.",
        minimum=0,
        restart_required=False,
    ),
    "catalog_revision_retention": _spec(
        "catalog_revision_retention",
        "int",
        "mcp-servers",
        "MCP catalog revisions retained beyond the currently promoted "
        "revision (default 5; 0 = keep all revisions). Older eligible "
        "revisions are deleted on promotion/rollback and at startup-sync "
        "capture; the promoted revision, the one-step-rollback revision, "
        "the latest revision, staged revisions and revisions with an "
        "in-flight HITL re-check are always kept.",
        minimum=0,
        maximum=1000,
        restart_required=False,
    ),
    # --- Git-backed skill sources -----------------------------------------
    "skills_sync_poll_seconds": _spec(
        "skills_sync_poll_seconds",
        "int",
        "skills-sync",
        "How often the scheduler checks for due skill sources (seconds).",
        minimum=15,
        maximum=3600,
        restart_required=False,
    ),
    "skills_sync_default_interval": _spec(
        "skills_sync_default_interval",
        "int",
        "skills-sync",
        "Default per-source sync interval in seconds when a source does not set one.",
        minimum=60,
        maximum=604800,
        restart_required=False,
    ),
    "skills_sync_min_interval": _spec(
        "skills_sync_min_interval",
        "int",
        "skills-sync",
        "Minimum allowed per-source sync interval in seconds (default 5 minutes).",
        minimum=60,
        maximum=86400,
        restart_required=False,
    ),
    "skills_sync_max_repo_bytes": _spec(
        "skills_sync_max_repo_bytes",
        "int",
        "skills-sync",
        "Maximum bytes read from one source repository per sync.",
        minimum=1048576,
        maximum=1073741824,
        restart_required=False,
    ),
    "skills_sync_max_skills": _spec(
        "skills_sync_max_skills",
        "int",
        "skills-sync",
        "Maximum number of SKILL.md bundles accepted from one source sync.",
        minimum=1,
        maximum=10000,
        restart_required=False,
    ),
    "skills_sync_fetch_timeout_seconds": _spec(
        "skills_sync_fetch_timeout_seconds",
        "int",
        "skills-sync",
        "Wall-clock budget in seconds for one source fetch (ref resolution plus "
        "pack download); the HTTP socket timeout and in-transfer byte guard "
        "share this budget.",
        minimum=30,
        maximum=3600,
        restart_required=False,
    ),
    "skills_sync_allowed_hosts": _spec(
        "skills_sync_allowed_hosts",
        "string_list",
        "skills-sync",
        "HTTPS git hosts allowed as skill sources (exact host or *.suffix). "
        "Empty blocks every source.",
        restart_required=False,
    ),
    "skills_sync_revision_retention": _spec(
        "skills_sync_revision_retention",
        "int",
        "skills-sync",
        "Sync revisions kept per source (default 20; 0 = keep all).",
        minimum=0,
        maximum=1000,
        restart_required=False,
    ),
    "skills_sync_auto_apply_default": _spec(
        "skills_sync_auto_apply_default",
        "bool",
        "skills-sync",
        "Default for new sources: apply synced skills automatically instead of "
        "staging them for review.",
        restart_required=False,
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

# Every key has a stable order; the wizard subset additionally declares its
# group and conditional visibility. Unknown keys get a derived label and fall
# outside the wizard, so adding a config key never needs a frontend edit.
for _index, (_config_key, _config_spec) in enumerate(list(CONFIG_SPECS.items()), start=1):
    CONFIG_SPECS[_config_key] = replace(_config_spec, order=_index)

# Resolve the Settings group table into per-key metadata. Declaration order in
# SECTION_UI_GROUPS is the card order; nothing here changes a value, default,
# validation rule, section, route or sidebar order.
for _ui_section, _ui_groups in SECTION_UI_GROUPS.items():
    for _ui_group_order, _ui_group in enumerate(_ui_groups):
        for _ui_key in _ui_group.keys:
            CONFIG_SPECS[_ui_key] = replace(
                CONFIG_SPECS[_ui_key],
                ui_group=_ui_group.id,
                ui_group_label=_ui_group.label,
                ui_group_order=_ui_group_order,
                advanced=_ui_group.advanced,
            )

WIZARD_GROUP_ORDER: tuple[str, ...] = (
    "general",
    "authentication",
    "oidc",
    "audit",
    "secrets",
)


def wizard_groups() -> list[str]:
    """Ordered first-run wizard groups declared by the registry."""
    return list(WIZARD_GROUP_ORDER)


_OAUTH_WHEN = {"key": "agent_auth_mode", "equals": "oauth2"}
_WIZARD_METADATA: dict[str, tuple[str, int, dict[str, str] | None]] = {
    "app_name": ("general", 1, None),
    "public_base_url": ("general", 2, None),
    "log_level": ("general", 3, None),
    "session_cookie_secure": ("general", 4, None),
    "agent_auth_mode": ("authentication", 1, None),
    "session_ttl_hours": ("authentication", 2, None),
    "oidc_issuer_url": ("oidc", 1, _OAUTH_WHEN),
    "oidc_audience": ("oidc", 2, _OAUTH_WHEN),
    "oidc_role_claim": ("oidc", 3, _OAUTH_WHEN),
    "oidc_client_id": ("oidc", 4, _OAUTH_WHEN),
    "oidc_redirect_uri": ("oidc", 5, _OAUTH_WHEN),
    "oidc_agent_redirect_uri": ("oidc", 6, _OAUTH_WHEN),
    "oidc_ssl_verify": ("oidc", 7, _OAUTH_WHEN),
    "oidc_allowed_groups": ("oidc", 8, _OAUTH_WHEN),
    "clickhouse_url": ("audit", 1, None),
    "clickhouse_database": ("audit", 2, None),
    "clickhouse_user": ("audit", 3, None),
    "clickhouse_password": ("secrets", 3, None),
    "oidc_client_secret": ("secrets", 1, _OAUTH_WHEN),
    "webhook_secret": ("secrets", 2, None),
}
for _key, (_group, _order, _when) in _WIZARD_METADATA.items():
    CONFIG_SPECS[_key] = replace(
        CONFIG_SPECS[_key], wizard_group=_group, order=_order, visible_when=_when
    )

# Single-field rules that used to live in config.py now live with each spec.
for _key in ("log_level", "otel_exporter_otlp_protocol"):
    CONFIG_SPECS[_key] = replace(CONFIG_SPECS[_key], case_insensitive=True)
CONFIG_SPECS["otel_exporter_otlp_endpoint"] = replace(
    CONFIG_SPECS["otel_exporter_otlp_endpoint"], http_url=True
)


SECRET_KEYS: frozenset[str] = frozenset(k for k, s in CONFIG_SPECS.items() if s.secret)


def spec_for(key: str) -> ConfigSpec | None:
    return CONFIG_SPECS.get(key)


ClickhouseRole = Literal["bootstrap", "writer", "reader"]

CLICKHOUSE_ROLES: tuple[ClickhouseRole, ...] = ("bootstrap", "writer", "reader")


def resolve_clickhouse_credentials(
    specific_user: str,
    specific_password: str,
    legacy_user: str,
    legacy_password: str,
) -> tuple[str, str]:
    """Resolve one ClickHouse role's (user, password) pair.

    A named specific user wins as a pair: its password is the specific
    password (possibly empty for a passwordless account) and the legacy
    password is never borrowed for a different identity. With no specific
    user, a specific password alone is a password rotation for the legacy
    identity. With neither set, the legacy pair applies unchanged, so
    single-credential deployments behave byte-identically.
    """
    if specific_user.strip():
        return (specific_user.strip(), specific_password)
    if specific_password:
        return (legacy_user.strip(), specific_password)
    return (legacy_user.strip(), legacy_password)


def sections() -> list[str]:
    visible = {spec.section for spec in CONFIG_SPECS.values() if not spec.ui_hidden}
    ordered = [section for section in SECTION_ORDER if section in visible]
    return ordered + sorted(visible.difference(SECTION_ORDER))
