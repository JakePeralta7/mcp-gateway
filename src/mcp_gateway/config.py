from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GATEWAY_",
        env_file=".env",
        env_file_encoding="utf-8",
        # M6: Strict validation - typo in GATEWAY_* env vars will raise validation
        # error instead of silently ignoring them. This catches configuration
        # mistakes early.
        extra="forbid",
    )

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
    # Defaults to a platform temp directory when empty.
    audit_spool_dir: str = ""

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

    # Agent auth mode: "api_key" (default) or "oauth2" (MCP OAuth spec with Keycloak)
    agent_auth_mode: str = "api_key"  # api_key | oauth2

    # OIDC / Keycloak settings (only needed when agent_auth_mode == "oauth2")
    oidc_issuer_url: str = ""  # e.g. https://keycloak.example.com/realms/mcp-gateway
    oidc_audience: str = "mcp-gateway"  # expected aud claim in JWT
    oidc_role_claim: str = "groups"  # JWT claim containing user roles
    oidc_jwks_cache_ttl: int = 3600  # seconds to cache JWKS before refresh
    oidc_ssl_verify: bool = True  # set false only for dev with self-signed certs

    # OIDC AS facade — pre-registered client for DCR interception.
    # When set, the gateway acts as an Authorization Server facade, eliminating
    # DCR spam (all MCP clients receive this client_id instead of creating new
    # Keycloak clients per connection).
    oidc_client_id: str = ""  # e.g. "mcp-gateway" — pre-registered Keycloak client
    oidc_client_secret: str = ""  # only needed for confidential clients
    oidc_redirect_uri: str = ""  # e.g. http://localhost:8000/api/auth/oidc/callback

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
                "SESSION_COOKIE_SECURE=False but PUBLIC_BASE_URL uses HTTPS. "
                "Set GATEWAY_SESSION_COOKIE_SECURE=true in production."
            )
        return self.session_cookie_secure

    # --- Cross-field validation ------------------------------------------

    @model_validator(mode="after")
    def _validate_auth_config(self) -> "Settings":
        """Validate OAuth2 configuration when agent_auth_mode is oauth2."""
        # Validate agent_auth_mode enum
        valid_auth_modes = {"api_key", "oauth2"}
        if self.agent_auth_mode not in valid_auth_modes:
            raise ValueError(
                f"agent_auth_mode must be one of {sorted(valid_auth_modes)}, "
                f"got {self.agent_auth_mode!r}"
            )

        # OAuth2 mode requires issuer URL and client ID
        if self.agent_auth_mode == "oauth2":
            if not self.oidc_issuer_url:
                raise ValueError(
                    "agent_auth_mode=oauth2 requires GATEWAY_OIDC_ISSUER_URL to be set"
                )
            if not self.oidc_client_id:
                raise ValueError(
                    "agent_auth_mode=oauth2 requires GATEWAY_OIDC_CLIENT_ID to be set"
                )
            # If using AS facade, redirect URI is required
            if self.oidc_client_id and not self.oidc_redirect_uri:
                raise ValueError(
                    "oidc_client_id is set (AS facade) but oidc_redirect_uri is empty. "
                    "Set GATEWAY_OIDC_REDIRECT_URI (e.g. http://localhost:8000/api/auth/oidc/callback)"
                )

        # Validate tool_exposure_mode
        valid_exposure_modes = {"full", "search"}
        if self.tool_exposure_mode not in valid_exposure_modes:
            raise ValueError(
                f"tool_exposure_mode must be one of {sorted(valid_exposure_modes)}, "
                f"got {self.tool_exposure_mode!r}"
            )

        # Validate tool_search_strategy
        valid_search_strategies = {"bm25", "regex"}
        if self.tool_search_strategy not in valid_search_strategies:
            raise ValueError(
                f"tool_search_strategy must be one of {sorted(valid_search_strategies)}, "
                f"got {self.tool_search_strategy!r}"
            )

        # Validate tool_search_result_format
        valid_result_formats = {"json", "markdown"}
        if self.tool_search_result_format not in valid_result_formats:
            raise ValueError(
                f"tool_search_result_format must be one of {sorted(valid_result_formats)}, "
                f"got {self.tool_search_result_format!r}"
            )

        # Validate mcp_http_address_mode
        valid_address_modes = {"auto", "network", "published"}
        if self.mcp_http_address_mode not in valid_address_modes:
            raise ValueError(
                f"mcp_http_address_mode must be one of {sorted(valid_address_modes)}, "
                f"got {self.mcp_http_address_mode!r}"
            )

        # Validate mcp_env_delivery
        valid_env_delivery = {"auto", "env_file", "argv"}
        if self.mcp_env_delivery not in valid_env_delivery:
            raise ValueError(
                f"mcp_env_delivery must be one of {sorted(valid_env_delivery)}, "
                f"got {self.mcp_env_delivery!r}"
            )

        # Validate frontend_mode
        valid_frontend_modes = {"auto", "dist", "vite"}
        if self.frontend_mode not in valid_frontend_modes:
            raise ValueError(
                f"frontend_mode must be one of {sorted(valid_frontend_modes)}, "
                f"got {self.frontend_mode!r}"
            )

        # Validate docker_default_pull_policy
        valid_pull_policies = {"missing", "always", "never"}
        if self.docker_default_pull_policy not in valid_pull_policies:
            raise ValueError(
                f"docker_default_pull_policy must be one of {sorted(valid_pull_policies)}, "
                f"got {self.docker_default_pull_policy!r}"
            )

        # Validate docker_default_network
        valid_networks = {"none", "bridge", "host"}
        if self.docker_default_network not in valid_networks:
            # Also allow custom network names (non-empty, no whitespace)
            if not self.docker_default_network or any(
                ch.isspace() for ch in self.docker_default_network
            ):
                raise ValueError(
                    f"docker_default_network must be one of {sorted(valid_networks)} "
                    f"or a valid custom network name, got {self.docker_default_network!r}"
                )

        # Validate container_runtime
        valid_runtimes = {"docker", "podman", "auto"}
        if self.container_runtime not in valid_runtimes:
            raise ValueError(
                f"container_runtime must be one of {sorted(valid_runtimes)}, "
                f"got {self.container_runtime!r}"
            )

        # Validate log_level
        valid_log_levels = {"debug", "info", "warning", "error", "critical"}
        if self.log_level.lower() not in valid_log_levels:
            raise ValueError(
                f"log_level must be one of {sorted(valid_log_levels)}, "
                f"got {self.log_level!r}"
            )

        # Validate session_ttl_hours > 0
        if self.session_ttl_hours <= 0:
            raise ValueError("session_ttl_hours must be > 0")

        # Validate tool cache settings
        if self.tool_cache_ttl_seconds < 0:
            raise ValueError("tool_cache_ttl_seconds must be >= 0 (0 disables caching)")
        if self.tool_cache_max_entries <= 0:
            raise ValueError("tool_cache_max_entries must be > 0")

        # Validate resource limits
        if self.mcp_memory_limit_mb < 0:
            raise ValueError("mcp_memory_limit_mb must be >= 0")
        if self.mcp_cpus_limit < 0:
            raise ValueError("mcp_cpus_limit must be >= 0")
        if self.mcp_pids_limit < 0:
            raise ValueError("mcp_pids_limit must be >= 0")

        # Validate max_request_size_mb
        if self.max_request_size_mb <= 0:
            raise ValueError("max_request_size_mb must be > 0")

        # Validate heartbeat settings
        if self.mcp_heartbeat_interval_seconds < 0:
            raise ValueError("mcp_heartbeat_interval_seconds must be >= 0")
        if self.mcp_heartbeat_timeout_seconds <= 0:
            raise ValueError("mcp_heartbeat_timeout_seconds must be > 0")

        # Validate HITL timeout
        if self.hitl_timeout_seconds <= 0:
            raise ValueError("hitl_timeout_seconds must be > 0")

        # Validate OpenTelemetry exporter configuration
        valid_otel_protocols = {"grpc", "http"}
        if self.otel_exporter_otlp_protocol.lower() not in valid_otel_protocols:
            raise ValueError(
                "otel_exporter_otlp_protocol must be one of "
                f"{sorted(valid_otel_protocols)}, got {self.otel_exporter_otlp_protocol!r}"
            )
        if self.otel_exporter_otlp_endpoint and not self.otel_exporter_otlp_endpoint.startswith(
            ("http://", "https://")
        ):
            raise ValueError(
                "otel_exporter_otlp_endpoint must be an http(s) URL, "
                f"got {self.otel_exporter_otlp_endpoint!r}"
            )

        # Validate HTTP timeouts
        if self.mcp_http_connect_timeout_seconds <= 0:
            raise ValueError("mcp_http_connect_timeout_seconds must be > 0")
        if self.mcp_http_probe_interval_seconds <= 0:
            raise ValueError("mcp_http_probe_interval_seconds must be > 0")
        if self.mcp_http_request_timeout_seconds <= 0:
            raise ValueError("mcp_http_request_timeout_seconds must be > 0")
        if self.mcp_http_sse_read_timeout_seconds <= 0:
            raise ValueError("mcp_http_sse_read_timeout_seconds must be > 0")

        return self


settings = Settings()
