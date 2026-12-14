"""Container runtime adapter registry."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from mcp_gateway.mcps.connection import McpConnection

RUNTIME_ADAPTERS: dict[str, str] = {
    "docker": "mcp_gateway.mcps.runtime.docker.DockerContainerRuntime",
    "podman": "mcp_gateway.mcps.runtime.podman.PodmanContainerRuntime",
}

#: Transport adapter factories, beside ``RUNTIME_ADAPTERS`` and in the same
#: name -> class-path shape: values are import paths to the factory
#: functions in ``mcps/connection.py`` (a callable may also be registered
#: directly). The manager resolves transports solely through this spec.
TransportAdapterFactory = Callable[..., "McpConnection"]
TRANSPORT_ADAPTERS: dict[str, str | TransportAdapterFactory] = {
    "stdio": "mcp_gateway.mcps.connection.make_stdio_connection",
    "http": "mcp_gateway.mcps.connection.make_http_connection",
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


class UnknownTransportAdapterError(ValueError):
    """Raised when a configured MCP transport has no registered adapter."""


def transport_adapter_names() -> frozenset[str]:
    return frozenset(TRANSPORT_ADAPTERS)


def resolve_transport_adapter(value: str) -> TransportAdapterFactory:
    """Resolve a transport name to its factory, mirroring ``adapter_class_path``.

    String specs are import paths resolved here (as in
    ``runtime/factory.py``); callables registered directly are returned
    as-is. Unknown names list the registered transports.
    """
    normalized = str(value).strip().lower()
    if normalized not in TRANSPORT_ADAPTERS:
        registered = ", ".join(sorted(TRANSPORT_ADAPTERS))
        raise UnknownTransportAdapterError(
            f"unknown MCP transport: {value!r}. Registered transports: {registered}"
        )
    spec: str | TransportAdapterFactory | Any = TRANSPORT_ADAPTERS[normalized]
    if callable(spec):
        return cast(TransportAdapterFactory, spec)
    module_name, _, attr_name = str(spec).rpartition(".")
    resolved = getattr(import_module(module_name), attr_name)
    if not callable(resolved):
        raise RuntimeError(
            f"transport adapter {normalized!r} resolved to a non-callable: {spec!r}"
        )
    return cast(TransportAdapterFactory, resolved)


def validate_transport_registry() -> None:
    """Boot validation: every registered transport adapter must resolve."""
    for name in sorted(TRANSPORT_ADAPTERS):
        try:
            resolve_transport_adapter(name)
        except Exception as exc:  # noqa: BLE001 - re-raised as a boot failure below
            raise RuntimeError(
                f"transport adapter {name!r} failed to resolve: {exc}"
            ) from exc
