"""Container runtime adapter registry."""

from __future__ import annotations

import shutil

RUNTIME_ADAPTERS: dict[str, str] = {
    "docker": "mcp_gateway.mcps.runtime.docker.DockerContainerRuntime",
    "podman": "mcp_gateway.mcps.runtime.podman.PodmanContainerRuntime",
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
