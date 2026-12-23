"""Static application defaults.

Runtime configuration is stored in Postgres (``app_config`` / ``app_secrets``)
and loaded into this object by :mod:`mcp_gateway.config_store`. Ordinary
settings are never read from environment variables: the only out-of-band
inputs are the two bootstrap variables handled by :mod:`mcp_gateway.bootstrap`
(``MCP_GATEWAY_DATABASE_URL`` and ``MCP_GATEWAY_MASTER_KEY``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from mcp_gateway.bootstrap import load_bootstrap

if TYPE_CHECKING:
    from mcp_gateway.config_reader import ConfigReader


def validate_config_snapshot(values: Mapping[str, Any]) -> None:
    """Validate a complete config snapshot.

    Single-field rules live on :class:`ConfigSpec`; this function only applies
    them and checks the cross-field OAuth invariants. It is shared by
    ``Settings`` validation and the database config store so an API write cannot
    bypass rules that are otherwise enforced at startup.
    """
    from mcp_gateway.config_registry import CONFIG_SPECS

    normalized = dict(values)
    for key, value in list(normalized.items()):
        spec = CONFIG_SPECS.get(key)
        if spec is not None:
            normalized[key] = spec.validate(value)

    def value(key: str) -> Any:
        if key in normalized:
            return normalized[key]
        return CONFIG_SPECS[key].default

    # The gateway network name is the one egress network catalog entries may
    # join. Naming it after a Docker built-in mode ("bridge"/"host"/"none"/
    # "default") would smuggle that built-in past the catalog allowlist, so
    # reject builtin names outright.
    gateway_network = value("mcp_gateway_network")
    if isinstance(gateway_network, str) and gateway_network.strip().lower() in {
        "none",
        "bridge",
        "host",
        "default",
    }:
        raise ValueError(
            "mcp_gateway_network must not be a built-in network name "
            f"('none'/'bridge'/'host'/'default'), got {gateway_network!r}"
        )

    # The egress-tier network (T24a) must likewise not be a built-in name,
    # must differ from the gateway network (equal names would merge the
    # isolated egress tier back into the app-attached gateway tier and widen
    # every egress entry), and the gateway name must not be the egress tier
    # keyword itself, which would make catalog resolution ambiguous.
    egress_network = value("mcp_egress_network")
    if isinstance(egress_network, str) and egress_network.strip().lower() in {
        "none",
        "bridge",
        "host",
        "default",
    }:
        raise ValueError(
            "mcp_egress_network must not be a built-in network name "
            f"('none'/'bridge'/'host'/'default'), got {egress_network!r}"
        )
    if (
        isinstance(egress_network, str)
        and isinstance(gateway_network, str)
        and egress_network.strip().lower() == gateway_network.strip().lower()
    ):
        raise ValueError(
            "mcp_egress_network must differ from mcp_gateway_network "
            f"({gateway_network!r}), got {egress_network!r}"
        )
    if isinstance(gateway_network, str) and gateway_network.strip().lower() == "egress":
        raise ValueError(
            "mcp_gateway_network must not be the egress tier keyword 'egress', "
            f"got {gateway_network!r}"
        )

    # The proxied-tier network (T24b) follows the same rules: no built-in
    # name, distinct from both the gateway and open-egress networks, and no
    # tier keyword collision (a network literally named "egress"/"proxied"
    # would make catalog resolution ambiguous). The gateway and egress
    # names likewise must not be the "proxied" keyword.
    proxied_network = value("mcp_proxied_network")
    if isinstance(proxied_network, str) and proxied_network.strip().lower() in {
        "none",
        "bridge",
        "host",
        "default",
        "egress",
        "proxied",
    }:
        raise ValueError(
            "mcp_proxied_network must not be a built-in network name or tier "
            f"keyword ('none'/'bridge'/'host'/'default'/'egress'/'proxied'), "
            f"got {proxied_network!r}"
        )
    for other_key, other in (
        ("mcp_gateway_network", gateway_network),
        ("mcp_egress_network", egress_network),
    ):
        if (
            isinstance(proxied_network, str)
            and isinstance(other, str)
            and proxied_network.strip().lower() == other.strip().lower()
        ):
            raise ValueError(
                "mcp_proxied_network must differ from "
                f"{other_key} ({other!r}), got {proxied_network!r}"
            )
    if isinstance(gateway_network, str) and gateway_network.strip().lower() == "proxied":
        raise ValueError(
            "mcp_gateway_network must not be the proxied tier keyword 'proxied', "
            f"got {gateway_network!r}"
        )
    if isinstance(egress_network, str) and egress_network.strip().lower() == "proxied":
        raise ValueError(
            "mcp_egress_network must not be the proxied tier keyword 'proxied', "
            f"got {egress_network!r}"
        )

    # clickhouse_database is interpolated into CREATE DATABASE as a bare
    # identifier (it cannot be a bind parameter), so only a plain identifier
    # is safe; anything else could break out of the statement.
    database_name = value("clickhouse_database")
    if not isinstance(database_name, str) or not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]*", database_name
    ):
        raise ValueError(
            "clickhouse_database must be a plain identifier "
            f"(^[A-Za-z_][A-Za-z0-9_]*$), got {database_name!r}"
        )

    # An HTTPS public base URL with a non-Secure admin session cookie would
    # send the session credential over plaintext-eligible requests: refuse
    # the combination instead of merely warning. HTTP deployments (local
    # development) keep the insecure-cookie default valid.
    public_base_url = value("public_base_url")
    if (
        isinstance(public_base_url, str)
        and public_base_url.lower().startswith("https://")
        and not value("session_cookie_secure")
    ):
        raise ValueError(
            "public_base_url uses HTTPS but session_cookie_secure is false: "
            "the admin session cookie would not carry the Secure flag. "
            "Set session_cookie_secure=true, or use an http:// public_base_url"
        )

    if value("agent_auth_mode") == "oauth2":
        if not value("oidc_issuer_url"):
            raise ValueError("agent_auth_mode=oauth2 requires oidc_issuer_url to be set")
        if not value("oidc_client_id"):
            raise ValueError("agent_auth_mode=oauth2 requires oidc_client_id to be set")
        if not value("oidc_redirect_uri"):
            raise ValueError(
                "oidc_client_id is set (AS facade) but oidc_redirect_uri is empty "
                "(e.g. http://localhost:8000/api/auth/oidc/callback)"
            )
        if not value("oidc_agent_redirect_uri"):
            raise ValueError(
                "oidc_client_id is set (AS facade) but oidc_agent_redirect_uri is empty "
                "(e.g. http://127.0.0.1:19876/callback)"
            )


class Settings(BaseSettings):
    # Environment, dotenv and secret-file sources are disabled below: the
    # database is the only runtime config source. Values are seeded from these
    # defaults, then overwritten from Postgres on every app start.
    model_config = SettingsConfigDict(
        env_file=None,
        extra="forbid",
        # Never echo submitted values (database URL password, secret fields)
        # in ValidationError messages.
        hide_input_in_errors=True,
    )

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

    # Populated from MCP_GATEWAY_DATABASE_URL at import; the empty default
    # exists only for isolated Settings construction in tests and has no
    # implicit connection fallback. repr=False keeps the DSN/password out of
    # repr()/logs.
    database_url: str = Field(default="", repr=False)

    # --- ClickHouse (audit log store) ------------------------------------
    clickhouse_url: str = "http://clickhouse:8123"
    clickhouse_database: str = "gateway"
    # Audit identity. Empty user means the server default user ("default")
    # and empty password a passwordless account, preserving the local-dev
    # behaviour; set both for a least-privilege production user
    # (see operations/database.md). The password is a write-only secret.
    clickhouse_user: str = ""
    clickhouse_password: str = Field(default="", repr=False)
    # Per-role ClickHouse credentials (T28a). Each specific pair wins for
    # its role; an unset pair falls back to the legacy pair above (see
    # ``resolve_clickhouse_credentials``). Passwords are write-only secrets.
    clickhouse_bootstrap_user: str = ""
    clickhouse_bootstrap_password: str = Field(default="", repr=False)
    clickhouse_writer_user: str = ""
    clickhouse_writer_password: str = Field(default="", repr=False)
    clickhouse_reader_user: str = ""
    clickhouse_reader_password: str = Field(default="", repr=False)
    # Directory for the fail-open audit spool (JSONL file written when
    # ClickHouse is unreachable; replayed by the background relay task).
    # Defaults to the Docker Compose mount path; falls back to platform temp dir.
    audit_spool_dir: str = "/var/lib/mcp-gateway/spool"
    # Spool byte cap in MiB per replica: 100 by default, 0 = unbounded
    # (deliberate opt-out; the persisted value on pre-existing installs).
    # Beyond the cap the oldest spooled rows are dropped (loud log + metric)
    # so a long ClickHouse outage cannot fill the disk with spool files.
    # The cap is a combined budget for the active spool and the `.dead`
    # quarantine file; .dead rows are sacrificed first (see audit/spool.py).
    audit_spool_max_mb: int = 100
    # Audit retention: 90 days by default (D7). 0 is a deliberate operator
    # opt-out meaning retain forever. When > 0 the writer applies a
    # ClickHouse TTL at schema ensure (startup / relay recovery); returning
    # to 0 does not remove an existing TTL automatically.
    audit_retention_days: int = 90
    # "full" stores complete tool-call argument values in audit rows (the
    # pinned D7 default; values may include secrets/PII, bounded by the
    # 90-day retention above); "keys_hash" stores only argument keys plus
    # their hash.
    audit_arguments_mode: str = "full"  # full | keys_hash
    # Days after a decided (non-pending) approval before its stored arguments
    # are purged to {}; defaults to 90, 0 = keep arguments indefinitely.
    approval_retention_days: int = 90
    # Days to retain mcp_connection_events rows; defaults to 90, 0 = forever.
    connection_event_retention_days: int = 90
    # MCP catalog revisions retained beyond the currently promoted revision
    # (DP8: promoted + 5). Older eligible revisions are trimmed on the
    # catalog lifecycle path (promote/rollback and startup-sync capture);
    # the promoted revision, the one-step-rollback pointer, the latest
    # revision, staged revisions and any revision with an in-flight HITL
    # re-check are always kept. 0 disables trimming (keep all revisions).
    catalog_revision_retention: int = 5

    # --- Git-backed skill sources (EAB-54) -------------------------------
    # The sync loop ticks every poll interval and syncs sources whose
    # next_sync_at is due. Per-source intervals override the default and are
    # clamped to the minimum. An empty host allowlist means no source can be
    # registered or synced: outbound git is opt-in, HTTPS-only.
    skills_sync_poll_seconds: int = 60
    skills_sync_default_interval: int = 3600
    skills_sync_min_interval: int = 300
    skills_sync_max_repo_bytes: int = 33_554_432
    skills_sync_max_skills: int = 256
    # Per-attempt wall clock for ref resolution plus pack download; the HTTP
    # socket timeout and the in-transfer byte guard share this budget.
    skills_sync_fetch_timeout_seconds: int = 300
    skills_sync_allowed_hosts: list[str] = Field(default_factory=list)
    skills_sync_revision_retention: int = 20
    skills_sync_auto_apply_default: bool = False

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
    approval_secret: str = Field(default="", repr=False)

    # HMAC key for session-bound double-submit CSRF tokens (D6). Like
    # approval_secret, an empty value is generated once by ConfigStore
    # seeding and persisted encrypted in app_secrets, so every replica
    # shares it. Rotating it (effective on restart) invalidates
    # outstanding CSRF tokens; never log this value.
    csrf_secret: str = Field(default="", repr=False)

    # Comma-separated CIDRs of reverse proxies whose X-Forwarded-For header is
    # trusted when resolving the real client IP (rate limiter, audit, session
    # IPs, allowed_ips RBAC).  Empty (default) = trust nobody: the direct
    # peer address is used and any client-supplied header is ignored.
    trusted_proxies: str = ""

    # Optional HMAC key for outbound HITL webhook payloads
    # (X-Gateway-Signature: sha256=<hex digest of the raw JSON body)).
    # Empty (default) = webhooks are sent unsigned.
    webhook_secret: str = Field(default="", repr=False)

    # Agent auth mode: "api_key" (default) or "oauth2" (MCP OAuth via an OIDC issuer)
    agent_auth_mode: str = "api_key"  # api_key | oauth2

    # OIDC settings (only needed when agent_auth_mode == "oauth2")
    oidc_issuer_url: str = ""  # e.g. https://idp.example.com (discovery document URL)
    # Expected `aud` claim in agent JWTs. In AS-facade mode the pre-registered
    # `oidc_client_id` is accepted as an audience too (the provider may stamp
    # either), so setting this to the client id -- or leaving the legacy value
    # -- no longer causes the documented 401 loop.
    oidc_audience: str = "mcp-gateway"
    oidc_role_claim: str = (
        "groups"  # OIDC claim carrying group memberships for the human-login gate
    )
    # Human OIDC login gate: issuer groups (carried in oidc_role_claim)
    # whose members may sign in via OIDC. Empty (default) fails human OIDC
    # login closed; membership only, never a role mapping. Unrelated to
    # agent_auth_mode (agent auth stays api_key unless flipped separately).
    oidc_allowed_groups: list[str] = Field(default_factory=list)
    oidc_jwks_cache_ttl: int = 3600  # seconds to cache JWKS before refresh
    oidc_ssl_verify: bool = True  # set false only for dev with self-signed certs

    # OIDC AS facade — pre-registered client for DCR interception.
    # When set, the gateway acts as an Authorization Server facade, eliminating
    # DCR spam (all MCP clients receive this client_id instead of creating new
    # provider clients per connection).
    oidc_client_id: str = ""  # e.g. "mcp-gateway" — pre-registered provider client
    oidc_client_secret: str = Field(default="", repr=False)  # only needed for confidential clients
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
    # over OTLP when an endpoint is configured; otherwise spans are dropped
    # (there is deliberately no console exporter).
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
    # Default allows localhost, 127.0.0.1 and the IPv6 loopback ::1.
    # `testserver` is included for FastAPI TestClient compatibility.
    allowed_hosts: list[str] = Field(
        default_factory=lambda: [
            "localhost",
            "127.0.0.1",
            "::1",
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

    # Isolated egress-tier network for stdio MCPs that need outbound
    # connections but no peering with the gateway app (T24a). The app service
    # is deliberately NOT attached to this network in compose.yaml, so
    # egress-tier containers cannot reach the app or gateway-tier HTTP MCPs.
    # This stays an ordinary bridge with open NAT egress (T24b keeps the T24a
    # meaning): it serves entries that cannot be meaningfully allowlisted or
    # are not proven to honor proxy env vars.
    mcp_egress_network: str = "mcp-egress-net"

    # Internal proxied-egress network (T24b) for stdio MCPs whose upstreams
    # are fixed, enumerable destinations and whose HTTP client honors
    # HTTP_PROXY/HTTPS_PROXY. The network is internal (no NAT): the only
    # outbound path is the allowlisting egress-proxy service, whose URL is
    # injected into proxied-tier containers' env at launch. The app service
    # is deliberately NOT attached here either.
    mcp_proxied_network: str = "mcp-proxied-egress-net"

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

    # Registry-backed operational values that used to be applied only to the
    # legacy Settings overlay. Declaring them here makes registry/Settings parity
    # checkable and removes the silent hasattr() skip in ConfigStore.
    setup_completed: bool = False
    rbac_cache_ttl: int = 30
    # Per-agent tool-call quota (0 = unlimited); enforced in the gatekeeper
    # against the shared Postgres counters, hot-reloadable via ConfigStore.
    agent_tool_calls_per_minute: int = 0
    db_retry_max_attempts: int = 3
    db_retry_base_delay_ms: int = 100
    db_retry_max_delay_ms: int = 5000
    # Explicit QueuePool budget for the main engine (fleet pattern, see
    # docs/content/operations/database.md "Connection pooling" for the
    # arithmetic against Postgres max_connections). LISTEN connections use
    # dedicated NullPool engines in the notifiers, so they never drain this
    # pool. Restart-required: the engine is configured at app startup and
    # rebuilt once DB-loaded pool knobs are known (serving preload, or the app
    # lifespan for direct create_app callers). These are CODE defaults for new
    # installs; a persisted DB row still wins on existing installs until an
    # operator adopts the new value (the docs name the adoption step).
    db_pool_size: int = 5
    db_max_overflow: int = 5
    # Seconds before a pooled connection is recycled (-1 = never, the old
    # SQLAlchemy default and still the value persisted on pre-existing
    # installs). The finite code default bounds how long a connection can
    # live across a Postgres failover/restart.
    db_pool_recycle_seconds: int = 3600
    # Seconds a borrower waits for a pooled connection before failing fast
    # instead of queueing unboundedly when Postgres is saturated.
    db_pool_timeout_seconds: int = 30
    # Per-connection Postgres statement_timeout (ms) for the main pool;
    # 0 disables. Always transmitted as a startup parameter, including "0"
    # (see db/session.py), so a server-global default cannot silently apply.
    db_statement_timeout_ms: int = 60_000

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

    def clickhouse_credentials(self, role: str) -> tuple[str, str]:
        """Resolved (user, password) for one ClickHouse role.

        ``role`` is ``bootstrap``, ``writer`` or ``reader``. Resolution is
        the registry's ``resolve_clickhouse_credentials``: a named specific
        pair wins for its role, otherwise the legacy ``clickhouse_user`` /
        ``clickhouse_password`` pair applies unchanged.
        """
        from mcp_gateway.config_registry import resolve_clickhouse_credentials

        pairs = {
            "bootstrap": (self.clickhouse_bootstrap_user, self.clickhouse_bootstrap_password),
            "writer": (self.clickhouse_writer_user, self.clickhouse_writer_password),
            "reader": (self.clickhouse_reader_user, self.clickhouse_reader_password),
        }
        if role not in pairs:
            raise ValueError(f"unknown clickhouse role {role!r}")
        specific_user, specific_password = pairs[role]
        return resolve_clickhouse_credentials(
            specific_user,
            specific_password,
            self.clickhouse_user,
            self.clickhouse_password,
        )

    # --- Validation -------------------------------------------------------

    @model_validator(mode="before")
    @classmethod
    def _normalize_registry_values(cls, values: Any) -> Any:
        """Apply the registry's single-field rules before Pydantic coercion."""
        if not isinstance(values, dict):
            return values
        from mcp_gateway.config_registry import CONFIG_SPECS

        normalized = dict(values)
        for key, value in list(normalized.items()):
            spec = CONFIG_SPECS.get(key)
            if spec is not None:
                normalized[key] = spec.validate(value)
        return normalized

    @model_validator(mode="after")
    def _validate_auth_config(self) -> Settings:
        """Validate the snapshot with the same rules the DB store uses."""
        validate_config_snapshot(self.model_dump())
        return self


# The bootstrap environment supplies only the deployment wiring needed to reach
# the database and decrypt its secrets. Everything else is seeded from the
# defaults above and then replaced by the database-backed config store.
bootstrap = load_bootstrap()
settings = Settings(database_url=bootstrap.database_url)


def get_public_base_url(reader: ConfigReader | None = None) -> str:
    """Return the configured public base URL with trailing slash removed.

    ``public_base_url`` is restart-required because startup-bound OAuth and
    proxy components snapshot it, so the process-level ``settings`` object can
    lag behind the database. Request-time URL construction (e.g. the agent MCP
    URL shown in the admin UI) must use the saved value immediately; only the
    startup-bound consumers need to wait for a restart.

    ``reader`` is an optional injected runtime-config source for unit tests and
    embedders; production callers keep the process-wide ``ConfigStore`` default.
    """
    value: object = settings.public_base_url
    if reader is not None:
        try:
            value = reader.get("public_base_url", value)
        except RuntimeError:
            value = settings.public_base_url
    else:
        try:
            from mcp_gateway.config_store import ConfigStore

            store = ConfigStore.instance()
            if store.loaded:
                value = store.get("public_base_url", value)
        except RuntimeError:
            # ConfigStore is not configured yet (early startup / direct unit use).
            pass
    return (value or "").rstrip("/") if isinstance(value, str) else ""
