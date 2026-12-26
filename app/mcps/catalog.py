"""MCP catalog schema, shipped presets, and the in-process runtime snapshot.

The YAML files under ``catalog_data/`` are *presets*: they seed a fresh Postgres
database once via :mod:`app.mcps.catalog_store`. After seeding, the
database is authoritative and this module's ``CATALOG`` dict is a read-through
snapshot for the synchronous manager/gatekeeper call sites. Admin writes reload
that snapshot in place and notify other replicas.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.config import settings
from app.mcps.runtime import (
    DEFAULT_EGRESS_NETWORK,
    DEFAULT_PROXIED_NETWORK,
    EGRESS_NETWORK_TIER,
    EGRESS_PROXY_URL,
    PROXIED_NETWORK_TIER,
    ContainerConfig,
    HttpTarget,
    validate_absolute_path,
    validate_image_ref,
)

logger = logging.getLogger(__name__)

_CATALOG_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,99}$")
_CATALOG_KEY_ERROR = (
    "key must be 2-100 lowercase letters, digits, hyphens or underscores, "
    "starting with a letter or digit"
)


def validate_catalog_key(key: str) -> str:
    """Validate a catalog key (DNS-label-like, used in tool/UI identifiers)."""
    if not _CATALOG_KEY_PATTERN.fullmatch(key):
        raise ValueError(_CATALOG_KEY_ERROR)
    return key


@dataclass(frozen=True)
class EnvVarSpec:
    """Declaration of an environment variable the MCP container requires.

    ``secret`` marks a credential that must be masked in the admin UI and never
    echoed back out of the API. Non-secret values (URLs, timeouts, regions) stay
    visible so they can be proofread before saving.
    """

    name: str
    description: str = ""
    required: bool = True
    default: str | None = None
    secret: bool = False


@dataclass(frozen=True)
class McpCatalogEntry:
    """A known-good ``mcp/*`` image admins can instantiate an MCP from.

    The entry is the full launch spec for the image: the base image, an
    optional command override, environment variables, and (optionally) a
    declaration that the MCP needs persistent storage via ``data_path``.

    ``transport`` selects how the gateway talks to the container: ``stdio``
    wires the container's pipes into the MCP session, while ``http`` expects
    the image's default CMD to start an HTTP MCP server reachable at
    ``http://<host>:<container_port><path>``.
    """

    key: str
    name: str
    description: str
    image: str
    command: tuple[str, ...] = ()
    env: tuple[EnvVarSpec, ...] = ()
    persistent: bool = False
    data_path: str | None = None
    tool_annotations: dict[str, dict[str, bool]] = field(default_factory=dict)
    transport: str = "stdio"
    container_port: int | None = None
    path: str = "/mcp"
    publish: bool = True
    network: str | None = None
    disable_network: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    # High-privilege MCPs (GitHub, ClickHouse, TrueNAS, S3) must not be
    # granted via a whole-MCP wildcard at policy write time (D5).
    high_privilege: bool = False
    # Catalog-store metadata. Shipped YAML entries carry a hash so drift from
    # the packaged default can be surfaced in the admin UI.
    source: str = "builtin"
    seed_hash: str | None = None
    revision: int = 0
    updated_at: str | None = None
    updated_by: str | None = None

    @property
    def is_http(self) -> bool:
        return self.transport == "http"

    @property
    def secret_env(self) -> frozenset[str]:
        """Names of env vars declared ``secret: true``.

        Used to mask values in the UI, redact them from API responses, and
        accept ``clear_secrets`` on update.
        """
        return frozenset(v.name for v in self.env if v.secret)


# --- network tiers (T24a + T24b) -------------------------------------------
#
# A catalog entry declares its tier with the network field. Literal -> tier
# -> actual Docker network (resolved by resolve_catalog_network):
#   unset, stdio / none       -> none tier    -> none
#   unset, http               -> gateway tier -> configured gateway network
#   gateway network name      -> gateway tier -> configured gateway network
#   egress keyword or configured egress network name
#                             -> egress tier  -> configured egress network
#                                (open NAT bridge, T24a meaning unchanged)
#   proxied keyword or configured proxied network name
#                             -> proxied tier -> configured proxied network
#                                (internal: true, no NAT; T24b)
# Every pre-T24b literal (unset, none, gateway name, egress/name) resolves
# exactly as before; only an explicit proxied re-tiers an entry onto the
# internal network. The app is NOT attached to either egress network in
# compose.yaml: open-egress MCPs keep NAT outbound reachability but cannot
# dial the app or gateway-tier HTTP MCPs, while proxied-tier MCPs
# have no direct outbound route at all and must use the egress-proxy
# service (proxy env injected at launch, see apply_egress_proxy_env).


def gateway_network_name() -> str:
    """The configured gateway-tier Docker network name."""
    return (settings.mcp_gateway_network or "").strip()


def egress_network_name() -> str:
    """The configured egress-tier Docker network name."""
    return (settings.mcp_egress_network or "").strip() or DEFAULT_EGRESS_NETWORK


def proxied_network_name() -> str:
    """The configured proxied-tier Docker network name (T24b, internal)."""
    return (settings.mcp_proxied_network or "").strip() or DEFAULT_PROXIED_NETWORK


def _is_egress_literal(value: str) -> bool:
    """Whether a catalog network literal names the egress tier."""
    return value == EGRESS_NETWORK_TIER or value == egress_network_name()


def _is_proxied_literal(value: str) -> bool:
    """Whether a catalog network literal names the proxied tier (T24b)."""
    return value == PROXIED_NETWORK_TIER or value == proxied_network_name()


def is_proxied_tier_network(value: str) -> bool:
    """Whether a launch-spec network value names the proxied tier.

    Accepts the ``proxied`` keyword and the configured proxied network name,
    mirroring the runtime snapshot clamp, so both catalog-resolved specs and
    stored snapshots are recognized.
    """
    return _is_proxied_literal(value.strip())


def resolve_catalog_network(network: str | None, *, is_http: bool) -> str:
    """Resolve a catalog ``network`` literal to its actual Docker network.

    Implements the tier table above. HTTP entries may never resolve to the
    egress tier (the app is not attached there, so it could not dial the
    container); asking for one raises instead of silently widening the
    tier or stranding the MCP.
    """
    if is_http:
        if network is None:
            return gateway_network_name()
        value = network.strip()
        if value == "none":
            return "none"
        if _is_egress_literal(value) or _is_proxied_literal(value):
            raise ValueError(
                "network 'egress'/'proxied' is not supported for http transport: "
                "the gateway app is not attached to the egress-tier networks "
                "and could not reach the container; use the gateway network"
            )
        return gateway_network_name()
    if network is None:
        return "none"
    value = network.strip()
    if value == "none":
        return "none"
    if _is_proxied_literal(value):
        return proxied_network_name()
    if _is_egress_literal(value):
        return egress_network_name()
    return gateway_network_name()


# --- YAML loader ---------------------------------------------------------


class _EnvVarModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    required: bool = True
    default: str | None = None
    secret: bool = False

    @model_validator(mode="after")
    def _secret_must_not_declare_default(self) -> _EnvVarModel:
        # A secret baked into the YAML ships to everyone who reads the repo.
        if self.secret and self.default is not None:
            raise ValueError(
                f"env var {self.name!r} is a secret but declares a default "
                f"({self.default!r}); a secret default would be committed to git"
            )
        return self


class _EntryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    name: str
    description: str = ""
    image: str
    command: list[str] = []
    env: list[_EnvVarModel] = []
    persistent: bool = False
    data_path: str | None = None
    tool_annotations: dict[str, dict[str, bool]] = {}
    transport: Literal["stdio", "http"] = "stdio"
    container_port: int | None = Field(default=None, ge=1, le=65535)
    path: str = "/mcp"
    publish: bool = True
    network: str | None = None
    disable_network: bool = False
    headers: dict[str, str] = {}
    high_privilege: bool = False

    @field_validator("image")
    @classmethod
    def _image_valid(cls, v: str) -> str:
        # Mirror of ContainerConfig's check (shared helper): the image is
        # appended to the container CLI argv with no `--` separator, so a
        # leading-dash or otherwise malformed reference must never be stored.
        return validate_image_ref(v)

    @field_validator("data_path")
    @classmethod
    def _data_path_valid(cls, v: str | None) -> str | None:
        # data_path becomes the target of `--mount type=volume,...` at launch;
        # require an absolute path with no commas (mount-spec injection).
        if v is None:
            return None
        return validate_absolute_path(v, label="data_path")

    @field_validator("network")
    @classmethod
    def _network_allowed(cls, v: str | None) -> str | None:
        # A catalog entry may only join no network ("none", or unset, which
        # entry_config maps per transport), the shared gateway network, the
        # isolated egress tier (T24a, "egress" keyword / configured name), or
        # the internal proxied tier (T24b, "proxied" keyword / configured
        # name). "host"/"bridge"/"default", infra networks
        # (e.g. the socket-proxy's), and arbitrary names would let an MCP
        # escape its isolation onto host or infrastructure networks. This
        # model is the shared validator for shipped YAML, the admin API
        # schema, and catalog_store rows, so every write path is covered.
        if v is None:
            return None
        v = v.strip()
        gateway = gateway_network_name()
        egress = egress_network_name()
        proxied = proxied_network_name()
        allowed = {"none", EGRESS_NETWORK_TIER, PROXIED_NETWORK_TIER}
        if gateway:
            allowed.add(gateway)
        if egress:
            allowed.add(egress)
        if proxied:
            allowed.add(proxied)
        if v not in allowed:
            raise ValueError(
                f"network {v!r} is not allowed: must be unset, 'none', an "
                f"egress tier ({EGRESS_NETWORK_TIER!r} / {PROXIED_NETWORK_TIER!r}), "
                f"or a configured tier network (gateway {gateway!r} / "
                f"egress {egress!r} / proxied {proxied!r})"
            )
        return v

    @model_validator(mode="after")
    def _http_fields_present(self) -> _EntryModel:
        if self.transport == "http" and self.container_port is None:
            raise ValueError("container_port is required when transport is 'http'")
        if self.transport == "http" and self.disable_network:
            raise ValueError("disable_network is not supported for http transport")
        if (
            self.transport == "http"
            and self.network is not None
            and (
                _is_egress_literal(self.network.strip())
                or _is_proxied_literal(self.network.strip())
            )
        ):
            raise ValueError(
                "network 'egress'/'proxied' is not supported for http transport: "
                "the gateway app is not attached to the egress-tier networks "
                "and could not reach the container; use the gateway network"
            )
        return self


# Public aliases reused by the admin API so YAML and UI writes validate
# identically (extra="forbid", secret defaults rejected, http port required).
EnvVarModel = _EnvVarModel
CatalogEntryModel = _EntryModel


def entry_payload(entry: McpCatalogEntry) -> dict[str, Any]:
    """Serialize the editable fields of a catalog entry."""
    return {
        "key": entry.key,
        "name": entry.name,
        "description": entry.description,
        "image": entry.image,
        "command": list(entry.command),
        "env": [
            {
                "name": v.name,
                "description": v.description,
                "required": v.required,
                "default": v.default,
                "secret": v.secret,
            }
            for v in entry.env
        ],
        "persistent": entry.persistent,
        "data_path": entry.data_path,
        "tool_annotations": dict(entry.tool_annotations),
        "transport": entry.transport,
        "container_port": entry.container_port,
        "path": entry.path,
        "publish": entry.publish,
        "network": entry.network,
        "disable_network": entry.disable_network,
        "headers": dict(entry.headers),
        "high_privilege": entry.high_privilege,
    }


def entry_hash(entry: McpCatalogEntry) -> str:
    """Stable fingerprint used to detect drift from the shipped YAML default."""
    raw = json.dumps(entry_payload(entry), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_CATALOG_DATA_PACKAGE = "app.mcps.catalog_data"


def _catalog_data_dir() -> Path:
    """Return the on-disk path to the shipped catalog YAML directory."""
    return Path(resources.files(_CATALOG_DATA_PACKAGE))  # type: ignore[arg-type]


def load_catalog(directory: Path | str | None = None) -> dict[str, McpCatalogEntry]:
    """Load catalog entries from ``*.yaml`` / ``*.yml`` files.

    Invalid files are logged and skipped so one bad entry cannot prevent the
    gateway from starting. The returned dict is keyed by ``entry.key``.
    """
    base = Path(directory) if directory is not None else _catalog_data_dir()
    if not base.is_dir():
        logger.warning("catalog directory not found: %s", base)
        return {}

    catalog: dict[str, McpCatalogEntry] = {}
    for path in sorted(base.glob("*.y*ml")):
        try:
            entry = _load_entry_file(path)
        except (yaml.YAMLError, ValidationError, ValueError, OSError) as exc:
            logger.warning("skipping invalid catalog file %s: %s", path.name, exc)
            continue
        if entry.key in catalog:
            logger.warning(
                "duplicate catalog key %r (file %s); keeping first occurrence",
                entry.key,
                path.name,
            )
            continue
        catalog[entry.key] = entry
    return catalog


_shipped_high_privilege_keys: frozenset[str] | None = None


def shipped_high_privilege_keys() -> frozenset[str]:
    """Catalog keys flagged high privilege by the shipped YAML presets.

    The shipped flag is a floor for the write-time D5 guard: rows seeded
    before the ``high_privilege`` column existed carry the migration default
    (false), so the DB row alone would miss github/clickhouse/truenas/s3
    until an admin re-saves the entry. Cached once per process because the
    shipped presets do not change at runtime.
    """
    global _shipped_high_privilege_keys
    if _shipped_high_privilege_keys is None:
        _shipped_high_privilege_keys = frozenset(
            key for key, entry in load_catalog().items() if entry.high_privilege
        )
    return _shipped_high_privilege_keys


def effective_high_privilege(key: str, stored: bool) -> bool:
    """Effective high-privilege flag: the stored value OR the shipped floor.

    Single definition shared by the policy write-time guard and the catalog
    read API the UI derives its pre-save warning from, so both sides can
    never disagree about which MCPs are protected.
    """
    return stored or key in shipped_high_privilege_keys()


def _load_entry_file(path: Path) -> McpCatalogEntry:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"top-level YAML must be a mapping, got {type(raw).__name__}")
    model = _EntryModel.model_validate(raw)

    stem = path.stem
    if model.key != stem:
        raise ValueError(f"key {model.key!r} does not match filename stem {stem!r}")

    entry = McpCatalogEntry(
        key=model.key,
        name=model.name,
        description=model.description,
        image=model.image,
        command=tuple(model.command),
        env=tuple(
            EnvVarSpec(
                name=v.name,
                description=v.description,
                required=v.required,
                default=v.default,
                secret=v.secret,
            )
            for v in model.env
        ),
        persistent=model.persistent,
        data_path=model.data_path,
        tool_annotations=dict(model.tool_annotations),
        transport=model.transport,
        container_port=model.container_port,
        path=model.path,
        publish=model.publish,
        network=model.network,
        disable_network=model.disable_network,
        headers=dict(model.headers),
        high_privilege=model.high_privilege,
    )
    return replace(entry, seed_hash=entry_hash(entry))


CATALOG: dict[str, McpCatalogEntry] = load_catalog()


def replace_catalog(entries: dict[str, McpCatalogEntry]) -> None:
    """Swap the process-wide snapshot in place (importers keep their reference)."""
    CATALOG.clear()
    CATALOG.update(entries)


def list_catalog() -> list[McpCatalogEntry]:
    return [CATALOG[key] for key in sorted(CATALOG)]


def get_catalog(key: str) -> McpCatalogEntry | None:
    return CATALOG.get(key)


def merge_env(entry: McpCatalogEntry, env: dict[str, str]) -> dict[str, str]:
    """Build the final env dict: catalog defaults + user overrides."""
    merged: dict[str, str] = {}
    for spec in entry.env:
        if spec.default is not None:
            merged[spec.name] = spec.default
    merged.update(env)
    return merged


#: Proxy env vars forced on the proxied tier (T24b), both cases: Go's
#: ProxyFromEnvironment and most HTTP libraries read either spelling.
PROXY_ENV_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")

#: Loopback hosts that must never be sent to the egress proxy.
PROXY_LOOPBACK_NO_PROXY = ("localhost", "127.0.0.1", "::1")


def apply_egress_proxy_env(cfg: ContainerConfig) -> ContainerConfig:
    """Inject egress-proxy env vars for a proxied-tier launch spec (T24b).

    On the proxied tier the internal network has no NAT route, so the proxy
    is the container's only outbound path: HTTP_PROXY/HTTPS_PROXY (and the
    lowercase twins) are forced to the egress-proxy service URL and NO_PROXY
    is set to loopback (merged with any operator-supplied entries). An
    operator- or instance-supplied proxy value on this tier is overridden
    with a warning log -- never silently honored, because a different proxy
    (or none) would either bypass the allowlist or strand the MCP with no
    route out. Gateway/none/open-egress tiers, http specs, and
    disable_network specs pass through unchanged. The manager applies this
    in its launch path (mirroring CA-trust injection), so the injected vars
    ride the same env-file/argv delivery as every other container env var
    and are never baked into stored launch snapshots.
    """
    if cfg.disable_network or cfg.http is not None:
        return cfg
    if not is_proxied_tier_network(cfg.network):
        return cfg
    new_env = dict(cfg.env)
    for key in PROXY_ENV_VARS:
        existing = new_env.get(key)
        if existing is not None and existing != EGRESS_PROXY_URL:
            logger.warning(
                "ignoring operator-set %s=%r on proxied tier for %s; forcing egress proxy %s",
                key,
                existing,
                cfg.image_ref(),
                EGRESS_PROXY_URL,
            )
        new_env[key] = EGRESS_PROXY_URL
    for key in ("NO_PROXY", "no_proxy"):
        entries = [e.strip() for e in new_env.get(key, "").split(",") if e.strip()]
        merged = [
            *PROXY_LOOPBACK_NO_PROXY,
            *(e for e in entries if e not in PROXY_LOOPBACK_NO_PROXY),
        ]
        new_env[key] = ",".join(merged)
    if new_env == cfg.env:
        return cfg
    return cfg.model_copy(update={"env": new_env})


def http_target(entry: McpCatalogEntry) -> HttpTarget:
    """Build the :class:`HttpTarget` for an http-transport catalog entry.

    Shared by the manager and the admin API so both resolve an entry's endpoint
    (port, path, request headers) the same way.
    """
    if entry.container_port is None:
        raise ValueError(f"catalog entry {entry.key!r} has no container_port")
    return HttpTarget(
        container_port=entry.container_port,
        path=entry.path,
        publish=entry.publish,
        headers=dict(entry.headers),
    )


def entry_config(entry: McpCatalogEntry, env: dict[str, str] | None = None) -> ContainerConfig:
    """Build the container launch spec for a catalog entry plus env overrides.

    Shared by the admin API (which snapshots the spec onto the row) and the
    manager (which re-resolves it on every launch) so the two always agree.
    The catalog ``network`` literal resolves through
    :func:`resolve_catalog_network` to exactly one tier network: stdio
    entries default to no network, gateway-tier entries join the shared
    gateway network, egress-tier entries join the isolated (open NAT)
    egress network, proxied-tier entries join the internal proxied network,
    and http entries join the gateway network (the only network kind that
    resolves container names for the gateway to dial); ``disable_network``
    remains an explicit opt-out.
    """
    cfg = ContainerConfig(
        image=entry.image,
        command=list(entry.command),
        env=merge_env(entry, env or {}),
        network=resolve_catalog_network(entry.network, is_http=entry.is_http),
        disable_network=entry.disable_network,
    )
    if not entry.is_http:
        return cfg
    return cfg.model_copy(update={"http": http_target(entry)})
