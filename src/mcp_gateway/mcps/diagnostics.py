"""MCP launch diagnostics and preflight checks.

MCPs run as Docker containers, so the preflight verifies the container runtime
(docker CLI, mounted socket) and that configured environment references
resolve. Image availability is handled during the connect lifecycle
(:class:`~mcp_gateway.mcps.runtime.DockerContainerRuntime`).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp_gateway.mcps.runtime import ContainerConfig

__all__ = [
    "McpDiagnostic",
    "McpPreflightResult",
    "missing_env_refs",
    "preflight_container",
    "resolve_env",
    "resolve_headers",
    "interpolate",
]

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def interpolate(text: str, values: dict[str, str]) -> str:
    """Substitute ``${NAME}`` in ``text`` from ``values``, leaving unknowns verbatim.

    Callers that want an unset variable to collapse to nothing coerce it to
    ``""`` before calling (see :func:`resolve_headers`).
    """

    def _sub(m: re.Match[str]) -> str:
        value = values.get(m.group(1))
        return m.group(0) if value is None else value

    return _ENV_REF.sub(_sub, text)


def resolve_env(raw: dict[str, Any] | None) -> dict[str, str]:
    """Resolve ``${VAR}`` references in an MCP's env against its own env only.

    The substitution map is the MCP's env values themselves - never the
    gateway process environment, which would leak operator/host variables
    (planted or otherwise) into MCP containers. References may chain
    (``B=${A}``, ``C=${B}``); resolution iterates until stable, bounded so a
    reference cycle terminates. Unresolvable references are left verbatim so
    the launch preflight can report them by name (see
    :func:`missing_env_refs`).
    """
    values = {str(key): str(value) for key, value in (raw or {}).items()}
    for _ in range(len(values) + 1):
        resolved = {key: interpolate(value, values) for key, value in values.items()}
        if resolved == values:
            break
        values = resolved
    return values


def missing_env_refs(raw: dict[str, Any] | None) -> list[str]:
    """Names referenced by ``${VAR}`` in ``raw`` that the MCP's env does not define."""
    own_keys = {str(key) for key in (raw or {})}
    missing: set[str] = set()
    for value in (raw or {}).values():
        for name in _ENV_REF.findall(str(value)):
            if name not in own_keys:
                missing.add(name)
    return sorted(missing)


def resolve_headers(
    headers: dict[str, str] | None, env: dict[str, str] | None
) -> dict[str, str]:
    """Resolve outbound HTTP header templates against an MCP's env.

    Header values may reference the MCP's own env vars, e.g.
    ``{"Authorization": "Bearer ${API_TOKEN}"}``. A header referencing a variable
    the MCP does not define is dropped entirely rather than sent with an empty
    value: a missing credential must fail closed, not present an empty token.
    """
    values = {str(k): "" if v is None else str(v) for k, v in (env or {}).items()}
    out: dict[str, str] = {}
    for key, template in (headers or {}).items():
        names = _ENV_REF.findall(str(template))
        if any(values.get(name, "") == "" for name in names):
            continue
        out[str(key)] = interpolate(str(template), values)
    return out


@dataclass(frozen=True)
class McpDiagnostic:
    code: str
    message: str
    phase: str
    status: str = "error"
    executable: str | None = None
    container: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "phase": self.phase,
            "status": self.status,
            "executable": self.executable,
        }
        if self.container is not None:
            out["container"] = self.container
        return out


@dataclass(frozen=True)
class McpPreflightResult:
    ok: bool
    diagnostic: McpDiagnostic
    env: dict[str, str]
    executable_path: str | None
    started_at: float
    finished_at: float


def preflight_container(cfg: ContainerConfig) -> McpPreflightResult:
    """Preflight the launch spec of an MCP container.

    Container-level checks (image resolvability, network, mounts) are runtime
    concerns handled by :meth:`ContainerRuntime.preflight`; this only validates
    that any ``${VAR}`` references in the container env are resolvable.
    """
    started = time.time()

    def _finish(diagnostic: McpDiagnostic, ok: bool = False) -> McpPreflightResult:
        return McpPreflightResult(
            ok=ok,
            diagnostic=diagnostic,
            env=resolve_env(cfg.env),
            executable_path=None,
            started_at=started,
            finished_at=time.time(),
        )

    missing_env = missing_env_refs(cfg.env)
    if missing_env:
        names = ", ".join(missing_env)
        return _finish(
            McpDiagnostic(
                code="missing_env",
                message=f"Environment reference(s) are not set: {names}",
                phase="preflight",
                container={"image": cfg.image_ref()},
            )
        )

    return McpPreflightResult(
        ok=True,
        diagnostic=McpDiagnostic(
            code="preflight_ok",
            message="Container launch preflight passed.",
            phase="preflight",
            status="ok",
            container={"image": cfg.image_ref()},
        ),
        env=resolve_env(cfg.env),
        executable_path=None,
        started_at=started,
        finished_at=time.time(),
    )
