"""Per-process identity used for HA ownership (leases and audit spool files).

This is deployment wiring, not application configuration: a replica keeps the
same identity across restarts so its audit spool files are recovered by the
same process that wrote them. An explicit ``MCP_GATEWAY_REPLICA_ID`` wins over
the hostname hash; when scaling out, give every replica a distinct value.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import socket

logger = logging.getLogger(__name__)

_REPLICA_ID_ENV = "MCP_GATEWAY_REPLICA_ID"
# lease owner_id is String(64); the id is also used as a spool filename stem.
_VALID_REPLICA_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def _replica_id() -> str:
    configured = os.environ.get(_REPLICA_ID_ENV, "").strip()
    if configured:
        if _VALID_REPLICA_ID.fullmatch(configured):
            return configured
        logger.warning(
            "invalid_replica_id_env",
            extra={"variable": _REPLICA_ID_ENV, "value": configured[:64]},
        )
    # Kubernetes pod name / bare-metal hostname; Docker Compose pins the
    # hostname explicitly so this hash is stable across container recreation.
    hostname = socket.gethostname()
    return hashlib.sha256(hostname.encode()).hexdigest()[:12]


REPLICA_ID: str = _replica_id()
"""Stable identifier for this gateway replica, e.g. ``a1b2c3d4e5f6``."""
