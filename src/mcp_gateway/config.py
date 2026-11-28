"""Static application defaults.

Runtime configuration is stored in Postgres (``app_config`` / ``app_secrets``)
and loaded into this object by :mod:`mcp_gateway.config_store`. Environment
variables are deliberately not read: the only out-of-band input is the
``bootstrap.toml`` file handled by :mod:`mcp_gateway.bootstrap`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from mcp_gateway.bootstrap import load_bootstrap


def validate_config_snapshot(values: Mapping[str, Any]) -> None:
    """Validate cross-field invariants for a complete config snapshot.

    This is shared by ``Settings`` validation and the database config store so
    an API write cannot bypass rules that are otherwise enforced at startup.
    Missing keys fall back to the static defaults below.
    """

    def value(key: str, default: Any) -> Any:
        return values[key] if key in values else default

    valid_auth_modes = {"api_key", "oauth2"}
    agent_auth_mode = value("agent_auth_mode", "api_key")
    if agent_auth_mode not in valid_auth_modes:
        raise ValueError(
            f"agent_auth_mode must be one of {sorted(valid_auth_modes)}, "
            f"got {agent_auth_mode!r}"
        )

    oidc_issuer_url = value("oidc_issuer_url", "")
    oidc_client_id = value("oidc_client_id", "")
    oidc_redirect_uri = value("oidc_redirect_uri", "")
    oidc_agent_redirect_uri = value("oidc_agent_redirect_uri", "")
    if agent_auth_mode == "oauth2":
        if not oidc_issuer_url:
            raise ValueError("agent_auth_mode=oauth2 requires oidc_issuer_url to be set")
        if not oidc_client_id:
            raise ValueError("agent_auth_mode=oauth2 requires oidc_client_id to be set")
        if oidc_client_id and not oidc_redirect_uri:
            raise ValueError(
                "oidc_client_id is set (AS facade) but oidc_redirect_uri is empty "
                "(e.g. http://localhost:8000/api/auth/oidc/callback)"
            )
        if oidc_client_id and not oidc_agent_redirect_uri:
            raise ValueError(
                "oidc_client_id is set (AS facade) but oidc_agent_redirect_uri is empty "
                "(e.g. http://127.0.0.1:19876/callback)"
            )

    valid_exposure_modes = {"full", "search"}
    tool_exposure_mode = value("tool_exposure_mode", "full")
    if tool_exposure_mode not in valid_exposure_modes:
        raise ValueError(
            f"tool_exposure_mode must be one of {sorted(valid_exposure_modes)}, "
            f"got {tool_exposure_mode!r}"
        )

    valid_search_strategies = {"bm25", "regex"}
    tool_search_strategy = value("tool_search_strategy", "bm25")
    if tool_search_strategy not in valid_search_strategies:
        raise ValueError(
            f"tool_search_strategy must be one of {sorted(valid_search_strategies)}, "
            f"got {tool_search_strategy!r}"
        )

    valid_result_formats = {"json", "markdown"}
    tool_search_result_format = value("tool_search_result_format", "json")
    if tool_search_result_format not in valid_result_formats:
        raise ValueError(
            f"tool_search_result_format must be one of {sorted(valid_result_formats)}, "
            f"got {tool_search_result_format!r}"
        )

    valid_address_modes = {"auto", "network", "published"}
    mcp_http_address_mode = value("mcp_http_address_mode", "auto")
    if mcp_http_address_mode not in valid_address_modes:
        raise ValueError(
            f"mcp_http_address_mode must be one of {sorted(valid_address_modes)}, "
            f"got {mcp_http_address_mode!r}"
        )

    valid_env_delivery = {"auto", "env_file", "argv"}
    mcp_env_delivery = value("mcp_env_delivery", "auto")
    if mcp_env_delivery not in valid_env_delivery:
        raise ValueError(
            f"mcp_env_delivery must be one of {sorted(valid_env_delivery)}, "
            f"got {mcp_env_delivery!r}"
        )

    valid_frontend_modes = {"auto", "dist", "vite"}
    frontend_mode = value("frontend_mode", "auto")
    if frontend_mode not in valid_frontend_modes:
        raise ValueError(
            f"frontend_mode must be one of {sorted(valid_frontend_modes)}, "
            f"got {frontend_mode!r}"
        )

    valid_pull_policies = {"missing", "always", "never"}
    docker_default_pull_policy = value("docker_default_pull_policy", "missing")
    if docker_default_pull_policy not in valid_pull_policies:
        raise ValueError(
            f"docker_default_pull_policy must be one of {sorted(valid_pull_policies)}, "
            f"got {docker_default_pull_policy!r}"
        )

    valid_networks = {"none", "bridge", "host"}
    docker_default_network = value("docker_default_network", "bridge")
    if docker_default_network not in valid_networks:
        if not docker_default_network or any(ch.isspace() for ch in docker_default_network):
            raise ValueError(
                f"docker_default_network must be one of {sorted(valid_networks)} "
                f"or a valid custom network name, got {docker_default_network!r}"
            )

    valid_runtimes = {"docker", "podman", "auto"}
    container_runtime = value("container_runtime", "auto")
    if container_runtime not in valid_runtimes:
        raise ValueError(
            f"container_runtime must be one of {sorted(valid_runtimes)}, "
            f"got {container_runtime!r}"
        )

    log_level = str(value("log_level", "info")).lower()
    valid_log_levels = {"debug", "info", "warning", "error", "critical"}
    if log_level not in valid_log_levels:
        raise ValueError(f"log_level must be one of {sorted(valid_log_levels)}, got {log_level!r}")

    if value("session_ttl_hours", 12) <= 0:
        raise ValueError("session_ttl_hours must be > 0")
    if value("tool_cache_ttl_seconds", 3600) < 0:
        raise ValueError("tool_cache_ttl_seconds must be >= 0 (0 disables caching)")
    if value("tool_cache_max_entries", 10_000) <= 0:
        raise ValueError("tool_cache_max_entries must be > 0")
    if value("mcp_memory_limit_mb", 512) < 0:
        raise ValueError("mcp_memory_limit_mb must be >= 0")
    if value("mcp_cpus_limit", 1.0) < 0:
        raise ValueError("mcp_cpus_limit must be >= 0")
    if value("mcp_pids_limit", 256) < 0:
        raise ValueError("mcp_pids_limit must be >= 0")
    if value("mcp_container_stop_timeout_seconds", 10) <= 0:
        raise ValueError("mcp_container_stop_timeout_seconds must be > 0")
    if value("docker_cli_timeout_seconds", 30.0) <= 0:
        raise ValueError("docker_cli_timeout_seconds must be > 0")
    if value("max_request_size_mb", 50) <= 0:
        raise ValueError("max_request_size_mb must be > 0")
    if value("mcp_heartbeat_interval_seconds", 15.0) < 0:
        raise ValueError("mcp_heartbeat_interval_seconds must be >= 0")
    if value("mcp_heartbeat_timeout_seconds", 5.0) <= 0:
        raise ValueError("mcp_heartbeat_timeout_seconds must be > 0")
    if value("hitl_timeout_seconds", 300.0) <= 0:
        raise ValueError("hitl_timeout_seconds must be > 0")

    valid_otel_protocols = {"grpc", "http"}
    otel_protocol = str(value("otel_exporter_otlp_protocol", "grpc")).lower()
    if otel_protocol not in valid_otel_protocols:
        raise ValueError(
            "otel_exporter_otlp_protocol must be one of "
            f"{sorted(valid_otel_protocols)}, got {otel_protocol!r}"
        )
    otel_endpoint = value("otel_exporter_otlp_endpoint", "")
    if otel_endpoint and not str(otel_endpoint).startswith(("http://", "https://")):
        raise ValueError(
            "otel_exporter_otlp_endpoint must be an http(s) URL, "
            f"got {otel_endpoint!r}"
        )

    if value("mcp_http_connect_timeout_seconds", 60.0) <= 0:
        raise ValueError("mcp_http_connect_timeout_seconds must be > 0")
    if value("mcp_http_probe_interval_seconds", 0.5) <= 0:
        raise ValueError("mcp_http_probe_interval_seconds must be > 0")
    if value("mcp_http_request_timeout_seconds", 30.0) <= 0:
        raise ValueError("mcp_http_request_timeout_seconds must be > 0")
    if value("mcp_http_sse_read_timeout_seconds", 300.0) <= 0:
        raise ValueError("mcp_http_sse_read_timeout_seconds must be > 0")


class Settings(BaseSettings):
    # Environment, dotenv and secret-file sources are disabled below: the
    # database is the only runtime config source. Values are seeded from these
    # defaults, then overwritten from Postgres on every app start.
    model_config = SettingsConfigDict(env_file=None, extra="forbid")

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Ignore every environment-backed source, including private prefixes."""
        return (init_settings,)

    app_name: str = "mcp-gateway"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"

    database_url: str = "postgresql+asyncpg://gateway:gateway@db:5432/gateway"

    # --- ClickHouse (audit log store) ------------------------------------
    clickhouse_url: str = "http://clickhouse:8123"
    clickhouse_database: str = "gateway"
    # Directory for the fail-open audit spool (JSONL file written when
    # ClickHouse is unreachable; replayed by the background relay task).
    # Defaults to the Docker Compose mount path; falls back to platform temp dir.
    audit_spool_dir: str = "/var/lib/mcp-gateway/spool"

    session_cookie_name: str = "mcp_admin_session"
    # M6: Session cookie secure flag. Should be True in production (behind HTTPS).
    # Defaults to False for local development; set to true when deployed.
    session_cookie_secure: bool = False
    session_ttl_hours: int = 12

    agent_key_prefix: str = "mcpk_"

    # HMAC key for one-time HITL approval decision tokens (the approve/reject
    # links embedded in approval webhooks).  When empty, a random key is
    # generated once and persisted in the app_settings table, so decision links
    # survive restarts without any configuration.  Set explicitly to share or
    # rotate the key out of band; unsetting it again invalidates outstanding
    # links (they are rejected, never accepted unsigned).
    approval_secret: str = ""

    # Comma-separated CIDRs of reverse proxies whose X-Forwarded-For header is
    # trusted when resolving the real client IP (rate limiter, audit, session
    # IPs, allowed_ips RBAC).  Empty (default) = trust nobody: the direct
    # peer address is used and any client-supplied header is ignored.
    trusted_proxies: str = ""

    # Optional HMAC key for outbound HITL webhook payloads
    # (X-Gateway-Signature: sha256=<hex digest of the raw JSON body)).
    # Empty (default) = webhooks are sent unsigned.
    webhook_secret: str = ""

    # Agent auth mode: "api_key" (default) or "oauth2" (MCP OAuth via an OIDC issuer)
    agent_auth_mode: str = "api_key"  # api_key | oauth2

    # OIDC settings (only needed when agent_auth_mode == "oauth2")
    oidc_issuer_url: str = ""  # e.g. https://idp.example.com (discovery document URL)
    oidc_audience: str = "mcp-gateway"  # expected aud claim in JWT
    oidc_role_claim: str = "groups"  # JWT claim containing user roles
    oidc_jwks_cache_ttl: int = 3600  # seconds to cache JWKS before refresh
    oidc_ssl_verify: bool = True  # set false only for dev with self-signed certs

    # OIDC AS facade — pre-registered client for DCR interception.
    # When set, the gateway acts as an Authorization Server facade, eliminating
    # DCR spam (all MCP clients receive this client_id instead of creating new
    # provider clients per connection).
    oidc_client_id: str = ""  # e.g. "mcp-gateway" — pre-registered provider client
    oidc_client_secret: str = ""  # only needed for confidential clients
    oidc_redirect_uri: str = ""  # e.g. http://localhost:8000/api/auth/oidc/callback
    # Separate loopback callback for MCP clients using the AS facade. Admin UI
    # login keeps oidc_redirect_uri; OpenCode configures this URI and port.
    oidc_agent_redirect_uri: str = ""  # e.g. http://127.0.0.1:19876/callback

    tool_cache_ttl_seconds: int = 3600
    tool_cache_max_entries: int = 10_000

    # --- Tool exposure / dynamic tool search -----------------------------
    #
    # When "search", an agent's tools/list returns only two synthetic tools
    # (search_tools + call_tool) instead of the full catalog, and tools are
    # discovered on demand. This keeps large catalogs out of the model's
    # context window. Agents may override the global default per agent.
    tool_exposure_mode: str = "full"  # full | search
    # Ranking strategy for the synthetic search tool.
    tool_search_strategy: str = "bm25"  # bm25 | regex
    # Maximum number of tools returned per search query.
    tool_search_max_results: int = 5
    # Only engage search mode when the agent's filtered catalog has at least
    # this many tools; 0 means always (when the mode is "search").
    tool_search_min_tools: int = 0
    # Comma-separated tool names that stay advertised alongside the synthetic
    # tools even in search mode (pinned high-frequency tools).
    tool_search_always_visible: str = ""
    # Rendering of search results: json (list_tools format) | markdown.
    tool_search_result_format: str = "json"  # json | markdown

    mcp_heartbeat_interval_seconds: float = 15.0  # 0 disables the crash watchdog
    mcp_heartbeat_timeout_seconds: float = 5.0

    # HITL (Human-in-the-Loop) approval timeout
    hitl_timeout_seconds: float = 300.0  # 5 minutes default

    # --- Observability ------------------------------------------------------
    # Prometheus metrics are always exposed at /metrics. Traces are exported
    # over OTLP when an endpoint is configured; otherwise they go to the
    # console (development convenience).
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_protocol: str = "grpc"  # grpc | http
    environment: str = "development"

    # Security: Request and resource limits
    max_request_size_mb: int = 50  # Maximum request body size in MB

    # --- Transport security (Origin/Host validation) -----------------------
    # Comma-separated list of allowed Origin headers for MCP endpoints.
    # Browser clients must send a matching Origin; non-browser clients may omit.
    # Default allows local Vite dev server and production frontend.
    allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ]
    )

    # Comma-separated list of allowed Host headers for MCP endpoints.
    # Supports exact match and wildcard subdomain (e.g., *.example.com).
    # Default allows localhost and 127.0.0.1. `testserver` is included for
    # FastAPI TestClient compatibility.
    allowed_hosts: list[str] = Field(
        default_factory=lambda: [
            "localhost",
            "127.0.0.1",
            "localhost:8000",
            "127.0.0.1:8000",
            "testserver",
        ]
    )

    docker_socket: str = "/var/run/docker.sock"
    # Upper bound for a single container-runtime CLI invocation. Without it a
    # hung CLI (e.g. an unresponsive socket proxy) can block the manager's
    # reconcile loop and every lifecycle admin endpoint indefinitely.
    docker_cli_timeout_seconds: float = 30.0
    docker_default_pull_policy: str = "missing"  # missing | always | never
    docker_default_network: str = "bridge"  # none | bridge | host
    compose_project: str | None = None  # labels spawned MCP containers into this compose project

    # Container runtime backend: "docker" | "podman" | "auto" (default: auto)
    # Auto detects docker first, then podman. CI can force podman.
    container_runtime: str = "auto"

    # --- HTTP transport for containerized MCPs ---------------------------
    #
    # MCPs whose catalog entry declares `transport: http` run their MCP server
    # inside the container and are dialled over Streamable HTTP instead of
    # stdio pipes. Reaching them depends on where the gateway itself runs:
    # a containerized gateway can use Docker's internal DNS, while a gateway
    # running on the host cannot and must use a published loopback port.

    # How the gateway addresses a containerized HTTP MCP.
    #   auto     - use Docker DNS when the gateway is itself containerized,
    #              otherwise use the published loopback port
    #   network  - always address it as http://<container-name>:<port>
    #   published - always address it as http://127.0.0.1:<published-port>
    mcp_http_address_mode: str = "auto"  # auto | network | published

    # How an MCP's environment is handed to `docker run`.
    #   env_file - write a private 0600 temp file and pass --env-file, so
    #              secrets never appear in the docker CLI's argv
    #   argv     - pass --env KEY=VALUE (readable from the process list)
    #   auto     - env_file when the daemon shares this process's filesystem,
    #              argv under docker-outside-of-Docker where it cannot
    mcp_env_delivery: str = "auto"  # auto | env_file | argv
    # Directory bind-mounted at the SAME absolute path into the gateway and
    # visible to the Docker daemon, so `docker run --env-file` works when the
    # gateway itself is containerized. Empty uses the process temp directory.
    mcp_env_dir: str = "/var/lib/mcp-gateway/env"

    # User-defined Docker network shared by the gateway container and HTTP MCP
    # containers. Created on demand. Ignored in "published" address mode.
    mcp_gateway_network: str = "mcp-gateway-net"

    # Budget for an HTTP MCP container to come up and accept connections.
    # A detached container reports "running" while its MCP server is still
    # booting, so the manager probes the endpoint until this expires.
    mcp_http_connect_timeout_seconds: float = 60.0
    mcp_http_probe_interval_seconds: float = 0.5

    # Per-request timeout for the gateway's outbound HTTP MCP client.
    mcp_http_request_timeout_seconds: float = 30.0
    # Read timeout for the server->client SSE stream of a Streamable HTTP
    # response. Must exceed the longest tool call the MCP may run.
    mcp_http_sse_read_timeout_seconds: float = 300.0

    # Host path of the PEM CA bundle bind-mounted (read-only) into MCP containers.
    # Bare-metal deployments only: the Docker daemon resolves bind sources
    # against the host filesystem, so this file must exist on the host.
    # Defaults to a file in the platform temp directory when unset.
    ca_bundle_path: str | None = None

    # Name of a Docker named volume shared between the gateway container and
    # MCP containers (mounted at /etc/mcp-gateway). Use this instead of
    # ca_bundle_path when the gateway itself runs in a container: bind-mount
    # sources are resolved on the host, so a bundle written inside the gateway
    # container would not be mountable. Takes precedence over ca_bundle_path.
    ca_bundle_volume: str | None = None

    # Container resource limits (prevents DOS via unbounded container resources)
    # Set to 0 to disable limits (not recommended for production)
    mcp_memory_limit_mb: int = 512  # Max memory per MCP container (MB)
    mcp_cpus_limit: float = 1.0  # Max CPUs per MCP container
    mcp_pids_limit: int = 256  # Max processes per MCP container (prevents fork bombs)
    mcp_container_stop_timeout_seconds: int = 10

    frontend_mode: str = "auto"  # auto | dist | vite
    vite_dev_url: str = "http://localhost:5173"
    web_dist_dir: Path = Path("web/dist")

    # Public-facing base URL used in RFC 9728 Protected Resource Metadata.
    # Defaults to http://{host}:{port}; set this in production.
    public_base_url: str = ""

    @property
    def web_dist(self) -> Path:
        return self.web_dist_dir

    @property
    def session_cookie_secure_effective(self) -> bool:
        """Return the effective session cookie secure value with a warning if misconfigured."""
        if not self.session_cookie_secure and self.public_base_url.startswith("https://"):
            import logging
            logging.getLogger(__name__).warning(
                "session_cookie_secure=false but public_base_url uses HTTPS. "
                "Enable session_cookie_secure in the Settings UI."
            )
        return self.session_cookie_secure

    # --- Cross-field validation ------------------------------------------

    @model_validator(mode="after")
    def _validate_auth_config(self) -> Settings:
        """Validate the snapshot with the same rules the DB store uses."""
        validate_config_snapshot(self.model_dump())
        return self


# The bootstrap file supplies only the deployment wiring needed to reach the
# database and decrypt its secrets. Everything else is seeded from the defaults
# above and then replaced by the database-backed config store.
bootstrap = load_bootstrap()
settings = Settings()
if bootstrap.database_url:
    settings.database_url = bootstrap.database_url


def get_public_base_url() -> str:
    """Return the configured public base URL with trailing slash removed.

    ``public_base_url`` is restart-required because startup-bound OAuth and
    proxy components snapshot it, so the process-level ``settings`` object can
    lag behind the database. Request-time URL construction (e.g. the agent MCP
    URL shown in the admin UI) must use the saved value immediately; only the
    startup-bound consumers need to wait for a restart.
    """
    value: object = settings.public_base_url
    try:
        from mcp_gateway.config_store import ConfigStore

        store = ConfigStore.instance()
        if store.loaded:
            value = store.get("public_base_url", value)
    except RuntimeError:
        # ConfigStore is not configured yet (early startup / direct unit use).
        pass
    return (value or "").rstrip("/") if isinstance(value, str) else ""
