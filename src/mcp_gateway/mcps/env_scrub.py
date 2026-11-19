"""Environment helpers shared by MCP launch, diagnostics, and the container runtime."""

from __future__ import annotations

import os

# Vars whose presence would leak gateway internals into a spawned subprocess
# (the docker CLI, which forwards its environment into MCP containers).
# GATEWAY_* carries gateway config/secrets (e.g. database URL with credentials);
# UV_* and VIRTUAL_ENV/PYTHONHOME/PYTHONPATH would bind a child Python to the
# gateway's own .venv/site-packages.
_GATEWAY_ENV_DROP_EXACT = {"VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"}
_GATEWAY_ENV_DROP_PREFIX = ("GATEWAY_", "UV_")


def scrub_gateway_env() -> dict[str, str]:
    """Return a copy of os.environ with gateway-internal vars removed.

    Used as the base environment when spawning the docker CLI (and thus MCP
    containers) so that:
    - gateway secrets/config (GATEWAY_*) do not leak into downstream servers,
    - PATH entries that point into the gateway's venv are stripped so that the
      system `docker` CLI is used instead of a venv copy.
    """
    cleaned: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _GATEWAY_ENV_DROP_EXACT:
            continue
        if key.startswith(_GATEWAY_ENV_DROP_PREFIX):
            continue
        cleaned[key] = value
    raw_path = cleaned.get("PATH", "")
    if raw_path:
        kept = [
            entry
            for entry in raw_path.split(os.pathsep)
            if entry and ".venv" not in entry and "/app/.venv" not in entry
        ]
        cleaned["PATH"] = os.pathsep.join(kept)
    return cleaned
