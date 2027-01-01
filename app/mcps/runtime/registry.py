"""Container runtime and MCP transport adapter registries."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from app.mcps.connection import McpConnection
    from app.mcps.runtime.base import ContainerConfig, ContainerRuntime

RUNTIME_ADAPTERS: dict[str, str] = {
    "docker": "app.mcps.runtime.docker.DockerContainerRuntime",
    "podman": "app.mcps.runtime.podman.PodmanContainerRuntime",
}

#: ``auto`` resolves to a concrete adapter but is still a valid config value.
RUNTIME_MODES: frozenset[str] = frozenset({*RUNTIME_ADAPTERS, "auto"})


class UnknownContainerRuntimeError(ValueError):
    """Raised when a configured container runtime has no adapter."""


def detect_auto_runtime() -> str:
    """Prefer Docker, then Podman, with Docker as the preflight-failing default."""
    if shutil.which("docker"):
        return "docker"
    if shutil.which("podman"):
        return "podman"
    return "docker"


def resolve_runtime(value: str) -> str:
    normalized = str(value).strip().lower()
    resolved = detect_auto_runtime() if normalized == "auto" else normalized
    if resolved not in RUNTIME_ADAPTERS:
        raise UnknownContainerRuntimeError(
            f"unknown container runtime: {value!r}. Use 'docker', 'podman', or 'auto'."
        )
    return resolved


def adapter_class_path(runtime: str) -> str:
    resolved = resolve_runtime(runtime)
    return RUNTIME_ADAPTERS[resolved]


@dataclass(frozen=True)
class TransportBuildContext:
    """Typed inputs for building an MCP transport connection.

    Replaces leaky union kwargs: every transport adapter receives the same
    explicit context instead of transport-specific keyword arguments.
    """

    runtime: ContainerRuntime
    cfg: ContainerConfig
    name: str
    ws_slug: str = ""
    ca_bundle_path: str | None = None
    skip_preflight: bool = False
    address_mode: str = "auto"
    in_container: bool | None = None


class TransportAdapter(Protocol):
    def __call__(self, ctx: TransportBuildContext) -> McpConnection: ...


TransportAdapterFactory = Callable[[TransportBuildContext], "McpConnection"]


class UnknownTransportAdapterError(ValueError):
    """Raised when a configured MCP transport has no registered adapter."""


@dataclass(frozen=True)
class TransportSpec:
    """Explicit in-repo transport contract.

    Owns transport identity/capabilities and the adapter factory reference.
    Catalog validation and runtime-config shaping that are transport-specific
    live on the spec so callers do not branch on transport names.
    """

    name: str
    adapter: str | TransportAdapterFactory
    is_http: bool = False

    def validate_catalog_model(self, model: Any) -> None:
        """Validate transport-specific catalog fields (fail closed)."""
        if self.is_http:
            if model.container_port is None:
                raise ValueError("container_port is required when transport is 'http'")
            if model.disable_network:
                raise ValueError("disable_network is not supported for http transport")
            if model.network is not None:
                from app.mcps.catalog import _is_egress_literal, _is_proxied_literal

                value = model.network.strip()
                if _is_egress_literal(value) or _is_proxied_literal(value):
                    raise ValueError(
                        "network 'egress'/'proxied' is not supported for http transport: "
                        "the gateway app is not attached to the egress-tier networks "
                        "and could not reach the container; use the gateway network"
                    )
        return None

    def resolve_network(self, network: str | None) -> str:
        """Resolve a catalog network literal for this transport."""
        from app.mcps.catalog import (
            _is_egress_literal,
            _is_proxied_literal,
            gateway_network_name,
        )

        if self.is_http:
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
            from app.mcps.catalog import proxied_network_name

            return proxied_network_name()
        if _is_egress_literal(value):
            from app.mcps.catalog import egress_network_name

            return egress_network_name()
        return gateway_network_name()

    def build_runtime_config(self, cfg: ContainerConfig, entry: Any) -> ContainerConfig:
        """Apply transport-specific runtime config to a launch spec."""
        if not self.is_http:
            return cfg
        from app.mcps.catalog import http_target

        return cfg.model_copy(update={"http": http_target(entry)})

    def resolve_adapter(self) -> TransportAdapterFactory:
        spec = self.adapter
        if callable(spec):
            return cast(TransportAdapterFactory, spec)
        module_name, _, attr_name = str(spec).rpartition(".")
        resolved = getattr(import_module(module_name), attr_name)
        if not callable(resolved):
            raise RuntimeError(
                f"transport adapter {self.name!r} resolved to a non-callable: {spec!r}"
            )
        return cast(TransportAdapterFactory, resolved)


#: Explicit in-repo transport specs. The manager/catalog resolve transports
#: solely through this registry; no transport branch lives in callers.
TRANSPORT_ADAPTERS: dict[str, TransportSpec] = {
    "stdio": TransportSpec(name="stdio", adapter="app.mcps.connection.make_stdio_connection"),
    "http": TransportSpec(
        name="http",
        adapter="app.mcps.connection.make_http_connection",
        is_http=True,
    ),
}


def transport_adapter_names() -> frozenset[str]:
    return frozenset(TRANSPORT_ADAPTERS)


def resolve_transport_spec(value: str) -> TransportSpec:
    normalized = str(value).strip().lower()
    spec = TRANSPORT_ADAPTERS.get(normalized)
    if spec is None:
        registered = ", ".join(sorted(TRANSPORT_ADAPTERS))
        raise UnknownTransportAdapterError(
            f"unknown MCP transport: {value!r}. Registered transports: {registered}"
        )
    return spec


def resolve_transport_adapter(value: str) -> TransportAdapterFactory:
    """Resolve a transport name to its adapter factory.

    Kept as a convenience wrapper around ``resolve_transport_spec``.
    """
    return resolve_transport_spec(value).resolve_adapter()


def validate_transport_registry() -> None:
    """Boot validation: every registered transport adapter must resolve."""
    for name in sorted(TRANSPORT_ADAPTERS):
        try:
            resolve_transport_spec(name).resolve_adapter()
        except Exception as exc:  # noqa: BLE001 - re-raised as a boot failure below
            raise RuntimeError(f"transport adapter {name!r} failed to resolve: {exc}") from exc
