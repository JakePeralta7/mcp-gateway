"""Apply Alembic migrations at application startup.

The database schema is owned by the ORM (``mcp_gateway.db.models``) but is
materialised through Alembic rather than ``create_all``: every model change
ships as a revision and the app runs ``upgrade head`` on boot. A Postgres
advisory lock serialises the upgrade so several gateway processes starting at
once cannot race.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from mcp_gateway.config import settings

logger = logging.getLogger(__name__)

# Arbitrary, stable key for the gateway schema-migration advisory lock.
_MIGRATION_LOCK_KEY = 0x6D637077  # "mcpw"

# .../src/mcp_gateway/db/migrate.py -> repo root (dev) or /app (container image)
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _script_location() -> Path:
    for candidate in (_REPO_ROOT / "alembic", Path.cwd() / "alembic"):
        if (candidate / "env.py").exists():
            return candidate
    raise RuntimeError(
        "Alembic script directory not found (looked in "
        f"{_REPO_ROOT / 'alembic'} and {Path.cwd() / 'alembic'})"
    )


def alembic_config():
    """Build an Alembic config rooted at the repo's ``alembic/`` directory."""
    from alembic.config import Config

    ini_path = _REPO_ROOT / "alembic.ini"
    cfg = Config(str(ini_path)) if ini_path.exists() else Config()
    cfg.set_main_option("script_location", str(_script_location()))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    return cfg


def upgrade_to_head(connection: Connection) -> None:
    """Run ``alembic upgrade head`` on an existing (transaction-free) connection."""
    from alembic import command

    cfg = alembic_config()
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, "head")


async def init_schema(engine: AsyncEngine) -> None:
    """Bring the schema up to head, serialised by a session advisory lock."""
    async with engine.connect() as lock_conn:
        await lock_conn.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK_KEY}
        )
        await lock_conn.commit()  # end the startup txn; the session lock persists
        try:
            async with engine.connect() as conn:
                await conn.run_sync(upgrade_to_head)
        finally:
            await lock_conn.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK_KEY}
            )
            await lock_conn.commit()
