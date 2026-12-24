"""Container runtime abstraction for MCP containers.

Provides a common interface (:class:`ContainerRuntime`) with implementations
for Docker and Podman. The runtime is selected by the ``container_runtime``
setting in **Settings** (docker|podman|auto).
"""

from __future__ import annotations

from .base import (
    BUILTIN_NETWORKS,
    DEFAULT_EGRESS_NETWORK,
    DEFAULT_PROXIED_NETWORK,
    EGRESS_NETWORK_TIER,
    EGRESS_PROXY_PORT,
    EGRESS_PROXY_SERVICE,
    EGRESS_PROXY_URL,
    PROXIED_NETWORK_TIER,
    ContainerConfig,
    ContainerMount,
    ContainerRuntime,
    ContainerRuntimeError,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ContainerStatus,
    ContainerVolume,
    HttpTarget,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
    PullPolicy,
    env_file_paths,
    runs_in_container,
    validate_absolute_path,
    validate_env_vars,
    validate_host_path,
    validate_image_ref,
    validate_volume_name,
)
from .docker import CliContainerRuntime, DockerContainerRuntime, RuntimeProfile
from .factory import create_runtime, get_runtime
from .podman import PodmanContainerRuntime

__all__ = [
    "BUILTIN_NETWORKS",
    "DEFAULT_EGRESS_NETWORK",
    "DEFAULT_PROXIED_NETWORK",
    "EGRESS_NETWORK_TIER",
    "EGRESS_PROXY_PORT",
    "EGRESS_PROXY_SERVICE",
    "EGRESS_PROXY_URL",
    "PROXIED_NETWORK_TIER",
    "ContainerConfig",
    "ContainerMount",
    "ContainerRuntime",
    "ContainerRuntimeError",
    "ContainerStatus",
    "ContainerVolume",
    "HttpTarget",
    "ImageNotAvailable",
    "ImagePullFailed",
    "McpEndpointNotReady",
    "PullPolicy",
    "ContainerRuntimeTimeout",
    "ContainerStartFailed",
    "env_file_paths",
    "runs_in_container",
    "validate_absolute_path",
    "validate_env_vars",
    "validate_host_path",
    "validate_image_ref",
    "validate_volume_name",
    "CliContainerRuntime",
    "RuntimeProfile",
    "DockerContainerRuntime",
    "PodmanContainerRuntime",
    "get_runtime",
    "create_runtime",
]
