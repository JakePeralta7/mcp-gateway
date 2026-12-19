"""Operator CLI: first-admin creation/recovery without the setup token.

Usage::

    python -m mcp_gateway.cli create-admin [--username USER] [--password PASS]
    python -m mcp_gateway.cli backup [--output-dir DIR] [--pg-dump-bin BIN]

Host-exec access is the authorization (no env preseeding anywhere): the
command bypasses the DB-backed setup token, runs the same atomic claim as
``POST /api/admin/bootstrap`` via :func:`create_first_admin`, clears the
token state on success (closing the HTTP setup path), audits
``admin_bootstrapped`` with ``method="cli"``, and refuses when an admin
user already exists. Missing arguments are prompted for; password prompts
never echo.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from mcp_gateway.audit.clickhouse import get_writer, set_writer
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.bootstrap import AlreadyBootstrappedError, create_first_admin
from mcp_gateway.config import bootstrap
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db import session as db_session
from mcp_gateway.logging_config import configure_logging

logger = logging.getLogger(__name__)


async def _run_create_admin(*, username: str, password: str) -> str:
    """Migrate + load config, claim the first admin, audit, return username."""
    try:
        ConfigStore.instance()
    except RuntimeError:
        ConfigStore.configure(bootstrap.master_key)

    db_session.ensure_engine_configured()
    await db_session.init_db()
    if db_session.session_factory is None:
        raise RuntimeError("session_factory is not configured")
    await ConfigStore.instance().start(db_session.session_factory)

    # Standalone CLI processes have no audit writer yet; create one (the
    # same fail-open writer the lifespan uses) so the creation is audited
    # for real. In-process callers (tests) that already have a writer keep
    # theirs and it is left running.
    writer = get_writer()
    owned_writer = None
    if writer is None:
        try:
            from mcp_gateway.app_factory import _init_audit_writer

            owned_writer = _init_audit_writer()
            await owned_writer.init()
            set_writer(owned_writer)
        except Exception:  # noqa: BLE001 - recovery must not die on audit setup
            logger.warning("cli audit writer unavailable; creation proceeds unaudited")
            owned_writer = None

    try:
        async with db_session.session_factory() as db:
            user = await create_first_admin(
                db,
                username=username,
                password=password,
                setup_token=None,
                via_cli=True,
            )
        await record_audit(
            actor_type="system",
            actor_id=None,
            operation="admin_bootstrapped",
            details=details(username=user.username, method="cli"),
        )
        return user.username
    finally:
        if owned_writer is not None:
            await owned_writer.close()
            set_writer(None)


def _prompt_username() -> str:
    return input("Admin username: ").strip()


def _prompt_password() -> str:
    password = getpass.getpass("Admin password: ")
    confirmation = getpass.getpass("Confirm admin password: ")
    if password != confirmation:
        raise ValueError("passwords do not match")
    return password


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint; returns the process exit code."""
    configure_logging("INFO")
    parser = argparse.ArgumentParser(
        prog="python -m mcp_gateway.cli",
        description="mcp-gateway operator commands (host-exec is the authorization).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    create = subparsers.add_parser(
        "create-admin",
        help="Create the first admin user; refuses when one already exists.",
    )
    create.add_argument("--username", help="admin username (prompted when omitted)")
    create.add_argument(
        "--password",
        help="admin password (prompted when omitted; prefer the prompt)",
    )
    backup = subparsers.add_parser(
        "backup",
        help="Write a pg_dump -Fc backup set (dump + manifest); see database.md.",
    )
    backup.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="backup output directory (default: GATEWAY_BACKUP_DIR, else <cwd>/data/backups)",
    )
    backup.add_argument(
        "--pg-dump-bin",
        default=None,
        help=(
            "pg_dump binary to run (default: GATEWAY_PG_DUMP_BIN, else pg_dump "
            "on PATH; major must be >= the server major)"
        ),
    )
    args = parser.parse_args(argv)

    if args.command == "backup":
        from mcp_gateway.backup import run_backup

        return run_backup(args.output_dir, args.pg_dump_bin)

    if args.command != "create-admin":  # unreachable; argparse enforces the set
        parser.error(f"unknown command: {args.command}")

    username = args.username or _prompt_username()
    try:
        password = args.password or _prompt_password()
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    try:
        created_username = asyncio.run(_run_create_admin(username=username, password=password))
    except AlreadyBootstrappedError:
        print("refused: an admin user already exists", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    print(f"created first admin user {created_username!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
