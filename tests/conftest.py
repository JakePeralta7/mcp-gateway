"""Shared test bootstrap for service-free collection.

``mcp_gateway.config`` loads and validates the bootstrap environment at import
time, and test modules import it at collection -- before any fixture runs. A
clean CI checkout has no bootstrap env vars, so collection would fail with
``SecretsError``. This conftest is imported before the test modules under
``tests/``, so it provides throwaway env values (dummy master key, unreachable
DSN) -- but only for variables not already set. The service-free tests never
connect to the database the DSN names; the e2e conftest installs its own
bootstrap env for the suites that do.
"""

from __future__ import annotations

import base64
import os

_DUMMY_DSN = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
_DUMMY_MASTER_KEY = base64.b64encode(b"0" * 32).decode("ascii")


def _ensure_bootstrap_env() -> None:
    if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
        os.environ["MCP_GATEWAY_DATABASE_URL"] = _DUMMY_DSN
    if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
        os.environ["MCP_GATEWAY_MASTER_KEY"] = _DUMMY_MASTER_KEY


_ensure_bootstrap_env()
