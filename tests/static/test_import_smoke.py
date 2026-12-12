"""Importing the app module must not require a reachable database.

Construction (``create_app``) builds components from the in-process Settings
snapshot; every database side effect (migration, config/catalog load, store
starts) lives in the app lifespan. This guards that split in a subprocess whose
bootstrap DSN points at a closed port: a connection attempt at import would
raise, and a long block would hit the timeout.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_import_main_without_reachable_database(tmp_path: Path) -> None:
    bootstrap = tmp_path / "bootstrap.toml"
    # A bootstrap file is still required at import (config reads it for the DSN
    # and master key); only the database behind it is unreachable.
    bootstrap.write_text(
        "[bootstrap]\n"
        'database_url = "postgresql+asyncpg://gateway:gateway@127.0.0.1:1/gateway"\n'
        'master_key = "RzD6XYYH0BvBjQQcgsXJnUtRkQ3hYw1pwR2B2fKeKg4="\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["MCP_GATEWAY_BOOTSTRAP"] = str(bootstrap)

    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-c", "import mcp_gateway.main"],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        timeout=10,
        check=False,
    )
    elapsed = time.monotonic() - started

    assert result.returncode == 0, (
        "importing mcp_gateway.main failed (it must not touch the database):\n"
        f"{result.stderr}"
    )
    assert elapsed < 10, f"importing mcp_gateway.main took {elapsed:.1f}s (>= 10s)"
