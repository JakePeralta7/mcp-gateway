"""Importing the app module must not require a reachable database.

Construction (``create_app``) builds components from the in-process Settings
snapshot; the serving wrapper (``ServingApp``) preloads the DB config snapshot
and the app lifespan owns the rest of the database side effects (migration,
config/catalog load, store starts). This guards that split in a subprocess
whose bootstrap DSN points at a closed port: a connection attempt at import
would raise, and a long block would hit the timeout.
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
        timeout=60,
        check=False,
    )
    elapsed = time.monotonic() - started

    assert result.returncode == 0, (
        "importing mcp_gateway.main failed (it must not touch the database):\n"
        f"{result.stderr}"
    )
    # Sanity bound only: imports take 4-8s on a slow Windows host (Docker
    # runtime detection included). The subprocess timeout is the real guard
    # against a hang; this catches a silent long block well below it.
    assert elapsed < 20, f"importing mcp_gateway.main took {elapsed:.1f}s (>= 20s)"
