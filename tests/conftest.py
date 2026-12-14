"""Shared test bootstrap for service-free collection.

``mcp_gateway.config`` loads ``bootstrap.toml`` at import time, and test
modules import it at collection -- before any fixture runs. Developers have
a git-ignored ``bootstrap.toml`` at the repo root, but a clean CI checkout
does not, so collection failed there with ``SecretsError`` while passing
locally. This conftest is imported before the test modules under ``tests/``,
so it provides a throwaway bootstrap (dummy master key, unreachable DSN)
mirroring ``tests/static/test_health.py`` and
``scripts/export_openapi.py`` -- but only when neither
``MCP_GATEWAY_BOOTSTRAP`` nor ``./bootstrap.toml`` already exists. The
service-free tests never connect to the database the DSN names; the e2e
conftest installs its own bootstrap for the suites that do.
"""

from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path

_BOOTSTRAP_DIR: tempfile.TemporaryDirectory[str] | None = None


def _ensure_bootstrap() -> None:
    global _BOOTSTRAP_DIR
    current = os.environ.get("MCP_GATEWAY_BOOTSTRAP")
    if current and Path(current).exists():
        return
    if Path("bootstrap.toml").exists():
        return
    _BOOTSTRAP_DIR = tempfile.TemporaryDirectory(prefix="mcp-gateway-tests-")
    path = Path(_BOOTSTRAP_DIR.name) / "bootstrap.toml"
    master_key = base64.b64encode(b"0" * 32).decode("ascii")
    path.write_text(
        "[bootstrap]\n"
        'database_url = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"\n'
        f'master_key = "{master_key}"\n',
        encoding="utf-8",
    )
    os.environ["MCP_GATEWAY_BOOTSTRAP"] = str(path)


_ensure_bootstrap()
