"""Throwaway bootstrap env helpers for service-free script imports.

``app.config`` validates the two bootstrap env vars at import time. Scripts
that import app modules without a configured environment provide dummy values
so imports succeed without connecting anywhere (the dummy DSN is never dialed).
"""

from __future__ import annotations

import base64
import contextlib
import os
from collections.abc import Iterator

_DUMMY_DATABASE_URL = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"


def _dummy_master_key() -> str:
    return base64.b64encode(b"0" * 32).decode("ascii")


def ensure_bootstrap_env() -> None:
    """Populate missing bootstrap env vars for the rest of this process."""
    if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
        os.environ["MCP_GATEWAY_DATABASE_URL"] = _DUMMY_DATABASE_URL
    if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
        os.environ["MCP_GATEWAY_MASTER_KEY"] = _dummy_master_key()


@contextlib.contextmanager
def temporary_bootstrap() -> Iterator[None]:
    """Provide dummy bootstrap env for an import, removing only what we set."""
    missing: list[str] = []
    if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
        os.environ["MCP_GATEWAY_DATABASE_URL"] = _DUMMY_DATABASE_URL
        missing.append("MCP_GATEWAY_DATABASE_URL")
    if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
        os.environ["MCP_GATEWAY_MASTER_KEY"] = _dummy_master_key()
        missing.append("MCP_GATEWAY_MASTER_KEY")
    try:
        yield
    finally:
        for name in missing:
            os.environ.pop(name, None)
