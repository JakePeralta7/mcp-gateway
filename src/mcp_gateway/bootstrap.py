"""Deployment bootstrap contract (environment-only).

The only out-of-band inputs the gateway needs are two environment variables:

* ``MCP_GATEWAY_DATABASE_URL``: the PostgreSQL DSN (including the database
  password) used to reach the gateway database.
* ``MCP_GATEWAY_MASTER_KEY``: a base64-encoded 32-byte key sealing the
  encrypted secrets stored in Postgres.

Everything else is configured in the UI and stored in Postgres. The legacy
``bootstrap.toml`` file (and ``MCP_GATEWAY_BOOTSTRAP``) is no longer read
or required; existing deployments translate its two values into the two
environment variables above (same key bytes keep stored secrets readable).

Generate a key with ``python -m mcp_gateway.bootstrap --generate``. Rotate the
key without exposing it in argv: set the old key in ``MCP_GATEWAY_MASTER_KEY``
and the new key in ``MCP_GATEWAY_NEW_MASTER_KEY``, then run
``python -m mcp_gateway.bootstrap --rewrap``.

A missing or malformed bootstrap variable is a hard error reported by name
only: silently generating an ephemeral key would make stored secrets
unreadable after a restart, and echoing secret values or raw DSNs would leak
them into logs and tracebacks.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from mcp_gateway.logging_config import configure_logging
from mcp_gateway.secrets import (
    MASTER_KEY_ENV,
    NEW_MASTER_KEY_ENV,
    SecretsError,
    encode_master_key,
    generate_master_key,
    load_master_key,
)

logger = logging.getLogger(__name__)

DATABASE_URL_ENV = "MCP_GATEWAY_DATABASE_URL"


@dataclass(frozen=True)
class Bootstrap:
    master_key: bytes = field(repr=False)
    database_url: str = field(repr=False)

    def __repr__(self) -> str:
        # Never render the master key or the DSN (which contains the DB
        # password) through repr()/str()/logging formatting.
        return "Bootstrap(database_url=<redacted>, master_key=<redacted>)"

    __str__ = __repr__


def load_database_url(raw: str | None, *, variable: str = DATABASE_URL_ENV) -> str:
    """Validate a PostgreSQL DSN and return it in asyncpg-driver form.

    The DSN must include a scheme understood by the gateway, a host, a
    database name, and a non-empty password. Errors name only the variable
    and the missing/invalid property -- never the raw input or password.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise SecretsError(
            f"{variable} is required: set it to the PostgreSQL DSN "
            "(postgresql+asyncpg://<user>:<password>@<host>:<port>/<database>)"
        )
    try:
        url = make_url(raw.strip())
    except ArgumentError, TypeError, ValueError:
        raise SecretsError(f"{variable} is not a valid PostgreSQL DSN") from None
    try:
        drivername = url.drivername
        backend = url.get_backend_name()
        host = url.host
        database = url.database
        password = url.password
        port = url.port
    except ArgumentError, TypeError, ValueError:
        raise SecretsError(f"{variable} is not a valid PostgreSQL DSN") from None
    if backend not in {"postgresql", "postgres"}:
        raise SecretsError(f"{variable} must be a PostgreSQL DSN (postgresql+asyncpg://...)")
    if not isinstance(host, str) or not host.strip():
        raise SecretsError(f"{variable} must include a database host")
    if port is not None and not (1 <= port <= 65535):
        raise SecretsError(f"{variable} has an invalid database port")
    if not isinstance(database, str) or not database.strip():
        raise SecretsError(f"{variable} must include a database name")
    if not isinstance(password, str) or not password:
        raise SecretsError(f"{variable} must include the database password")
    if drivername != "postgresql+asyncpg":
        # Normalize any PostgreSQL DSN spelling (postgresql://, +psycopg, ...)
        # to the asyncpg driver the gateway engine uses.
        url = url.set(drivername="postgresql+asyncpg")
    return url.render_as_string(hide_password=False)


def load_bootstrap(environ: Mapping[str, str] | None = None) -> Bootstrap:
    """Load and validate the two required bootstrap environment variables."""
    env = os.environ if environ is None else environ
    missing = [
        name for name in (DATABASE_URL_ENV, MASTER_KEY_ENV) if not (env.get(name) or "").strip()
    ]
    if missing:
        raise SecretsError(
            "Missing required bootstrap environment variable(s): "
            + ", ".join(missing)
            + ". Set the PostgreSQL DSN and a generated 32-byte base64 master key "
            "(see .env.example)."
        )
    database_url = load_database_url(env.get(DATABASE_URL_ENV))
    master_key = load_master_key(env, variable=MASTER_KEY_ENV)
    return Bootstrap(master_key=master_key, database_url=database_url)


async def _rewrap() -> None:
    """Re-wrap every database secret from the old key to the new key.

    Both keys come from environment variables, never argv:
    ``MCP_GATEWAY_MASTER_KEY`` (old/current) and
    ``MCP_GATEWAY_NEW_MASTER_KEY`` (new). The DSN comes from
    ``MCP_GATEWAY_DATABASE_URL``.
    """
    bootstrap = load_bootstrap()
    old_key = bootstrap.master_key
    new_key = load_master_key(os.environ, variable=NEW_MASTER_KEY_ENV)
    if old_key == new_key:
        raise SecretsError(
            f"{NEW_MASTER_KEY_ENV} must differ from {MASTER_KEY_ENV}; "
            "generate a fresh key with python -m mcp_gateway.bootstrap --generate"
        )

    # Import the app only after the bootstrap env is validated: importing
    # config_store pulls in config.py, which loads the bootstrap env.
    from mcp_gateway.config_store import ConfigStore
    from mcp_gateway.db.session import configure_engine, init_db, session_factory

    configure_engine(bootstrap.database_url)
    await init_db()
    store = ConfigStore.configure(new_key)
    if session_factory is None:
        raise RuntimeError("session_factory is not configured")
    count = await store.rewrap_secrets(old_key, new_key, session_factory)
    print(f"Re-wrapped {count} secret(s) under the new master key")


def main(argv: Sequence[str] | None = None) -> None:
    configure_logging("INFO")
    parser = argparse.ArgumentParser(description="MCP Gateway bootstrap helper")
    parser.add_argument(
        "--generate",
        action="store_true",
        help="print a new master key as a MCP_GATEWAY_MASTER_KEY=... env assignment",
    )
    parser.add_argument(
        "--rewrap",
        action="store_true",
        help=(
            "re-wrap all database secrets using MCP_GATEWAY_MASTER_KEY (old) and "
            "MCP_GATEWAY_NEW_MASTER_KEY (new); keys are never accepted on argv"
        ),
    )
    args = parser.parse_args(argv)
    if args.generate:
        print(f"{MASTER_KEY_ENV}={encode_master_key(generate_master_key())}")
    elif args.rewrap:
        asyncio.run(_rewrap())
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
