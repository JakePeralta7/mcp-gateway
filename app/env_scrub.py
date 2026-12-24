"""Neutral process-environment helpers for gateway child processes.

Used by backup, MCP launch/connection and the container runtime. This module
imports no MCP-domain or gateway-config modules; it reads ``os.environ`` only.
"""

from __future__ import annotations

import os

# Vars whose presence would leak gateway internals into a spawned subprocess
# (the docker CLI, which forwards its environment into MCP containers).
# GATEWAY_* and MCP_GATEWAY_INTERNAL_* are gateway config namespaces; the app
# does not read them any more, but they may still be present in an operator's
# shell. The MCP_GATEWAY_* bootstrap secrets (DB DSN/password, master key)
# must never reach downstream servers. UV_* and VIRTUAL_ENV/PYTHONHOME/
# PYTHONPATH would bind a child Python to the gateway's own .venv/site-packages.
_GATEWAY_ENV_DROP_EXACT = {
    "VIRTUAL_ENV",
    "PYTHONHOME",
    "PYTHONPATH",
    "MCP_GATEWAY_DATABASE_URL",
    "MCP_GATEWAY_MASTER_KEY",
    "MCP_GATEWAY_NEW_MASTER_KEY",
}
_GATEWAY_ENV_DROP_PREFIX = ("GATEWAY_", "MCP_GATEWAY_INTERNAL_", "UV_")


def scrub_gateway_env() -> dict[str, str]:
    """Return a copy of os.environ with gateway-internal vars removed.

    Used as the base environment when spawning the docker CLI (and thus MCP
    containers) so that:
    - gateway secrets/config (GATEWAY_*, MCP_GATEWAY_INTERNAL_*, and the
      MCP_GATEWAY_* bootstrap credentials) do not leak into downstream servers,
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
