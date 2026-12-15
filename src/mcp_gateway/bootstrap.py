"""Deployment bootstrap contract.

The only out-of-band input the gateway needs is a small ``bootstrap.toml``:
the Postgres DSN and the master encryption key used to seal database secrets.
Everything else is configured in the UI and stored in Postgres.

Example::

    [bootstrap]
    database_url = "postgresql+asyncpg://gateway:gateway@db:5432/gateway"
    master_key = "<base64 32-byte key>"

Generate a key with ``python -m mcp_gateway.bootstrap --generate``. The file is
read from ``MCP_GATEWAY_BOOTSTRAP`` when set, otherwise ``./bootstrap.toml``.
A missing or placeholder bootstrap file is a hard error: silently generating an
ephemeral key would make stored secrets unreadable after a restart.

Rotate the key with::

    python -m mcp_gateway.bootstrap --rewrap old-bootstrap.toml new-bootstrap.toml
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_gateway.logging_config import configure_logging
from mcp_gateway.secrets import (
    SecretsError,
    encode_master_key,
    generate_master_key,
    load_master_key,
)

logger = logging.getLogger(__name__)

DEFAULT_BOOTSTRAP_PATH = Path("bootstrap.toml")
_BOOTSTRAP_ENV = "MCP_GATEWAY_BOOTSTRAP"


@dataclass(frozen=True)
class Bootstrap:
    master_key: bytes
    database_url: str | None
    config: dict[str, Any]
    path: Path | None


def bootstrap_path() -> Path:
    return Path(os.environ.get(_BOOTSTRAP_ENV) or DEFAULT_BOOTSTRAP_PATH)


def load_bootstrap(path: Path | None = None) -> Bootstrap:
    """Load and validate ``bootstrap.toml``; a missing file is a hard error."""
    resolved = path or bootstrap_path()
    if not resolved.exists():
        raise SecretsError(
            f"{resolved} not found. Provide the Postgres DSN and a generated master key; "
            "see bootstrap.toml.example."
        )
    master_key = load_master_key(resolved)
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]

    parsed: dict[str, Any] = tomllib.loads(resolved.read_text(encoding="utf-8"))
    section = parsed.get("bootstrap", {}) if isinstance(parsed, dict) else {}
    database_url = section.get("database_url") if isinstance(section, dict) else None
    legacy_config = parsed.get("config") if isinstance(parsed, dict) else None
    if isinstance(legacy_config, dict) and legacy_config:
        raise SecretsError(
            "bootstrap.toml [config] is no longer supported; configure the app in "
            "the admin UI (stored in Postgres)"
        )
    return Bootstrap(
        master_key=master_key,
        database_url=database_url if isinstance(database_url, str) and database_url else None,
        config={},
        path=resolved,
    )


async def _rewrap(old_path: Path, new_path: Path) -> None:
    """Re-wrap every database secret from the old key to the new key."""
    old_key = load_master_key(old_path)
    new_bootstrap = load_bootstrap(new_path)
    if not new_bootstrap.database_url:
        raise SecretsError(f"{new_path} is missing [bootstrap].database_url")

    # Import the app only after the CLI paths are known: importing config_store
    # pulls in config.py, which loads the bootstrap file named by this env var.
    # Without this, --rewrap would fail when no ./bootstrap.toml exists.
    os.environ[_BOOTSTRAP_ENV] = new_path.as_posix()
    from mcp_gateway.config_store import ConfigStore
    from mcp_gateway.db.session import configure_engine, init_db, session_factory

    configure_engine(new_bootstrap.database_url)
    await init_db()
    store = ConfigStore.configure(new_bootstrap.master_key)
    if session_factory is None:
        raise RuntimeError("session_factory is not configured")
    count = await store.rewrap_secrets(old_key, new_bootstrap.master_key, session_factory)
    print(f"Re-wrapped {count} secret(s) under the new master key")


def main() -> None:
    configure_logging("INFO")
    parser = argparse.ArgumentParser(description="MCP Gateway bootstrap helper")
    parser.add_argument("--generate", action="store_true", help="print a new master key")
    parser.add_argument(
        "--rewrap",
        nargs=2,
        metavar=("OLD_BOOTSTRAP", "NEW_BOOTSTRAP"),
        help="re-wrap all database secrets from the old key to the new key",
    )
    args = parser.parse_args()
    if args.generate:
        print(encode_master_key(generate_master_key()))
    elif args.rewrap:
        asyncio.run(_rewrap(Path(args.rewrap[0]), Path(args.rewrap[1])))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
