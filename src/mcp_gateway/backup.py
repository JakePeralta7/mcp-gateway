"""Consistent logical backup producer: pg_dump -Fc plus a manifest.

Runs pg_dump (custom format) against the configured gateway database and
writes a timestamped dump plus a JSON manifest into an operator-configured
output directory, while the application keeps running. Scheduling,
encryption and off-host shipping of the finished set are deliberately not
done here: they belong to whatever external backup tooling the operator
runs, and this module only defines the producer contract such tooling
picks up. See docs/content/operations/database.md ("Backup").

The generic producer plumbing (pg_dump discovery, DSN facts, argv/env,
staged atomic publication, hashing and the manifest envelope) comes from the
exact-pinned ``quoin-backup`` package (ADR 0020). This module keeps the
gateway's own pieces: the ``MCP_GATEWAY_DATABASE_URL``/``GATEWAY_*`` names, the
SQLAlchemy database-facts read, the gateway manifest payload
(``database``, ``separate_custody`` notes, excluded filesystem state and the
ClickHouse note), its summary output and its restore documentation.

Consistency: pg_dump takes a single-transaction snapshot (repeatable
read), so the dump is internally consistent at one point in time and the
app may stay live; concurrent writes simply appear or not as a whole.

Key custody is enforced by design: the database password (parsed from
MCP_GATEWAY_DATABASE_URL) is passed to pg_dump through the PGPASSWORD
environment variable only -- never argv, manifests or logs -- and error
text is scrubbed of the password in both raw and percent-encoded forms.
The producer reads only MCP_GATEWAY_DATABASE_URL; the
MCP_GATEWAY_MASTER_KEY value that seals the encrypted secrets inside the
dump is never read, copied or written by this module. The manifest
records separate-custody items by name only. A dump without that master
key cannot decrypt the app_secrets rows or the encrypted MCP env values
it contains (see mcp_gateway.secrets), so the pair must be backed up
together, in separate custody.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from quoin_backup import (
    BackupError,
    DatabaseFacts,
    ManifestContext,
    SeparateCustodyItem,
    check_pg_dump_major,
    redact_secret,
)
from quoin_backup import (
    create_backup as create_producer_backup,
)
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from mcp_gateway import __version__
from mcp_gateway.bootstrap import DATABASE_URL_ENV, load_database_url
from mcp_gateway.env_scrub import scrub_gateway_env
from mcp_gateway.secrets import SecretsError

_MANIFEST_FORMAT_VERSION = 1
_METHOD = "pg_dump -Fc (custom format)"
_PG_DUMP_ENV_VAR = "GATEWAY_PG_DUMP_BIN"
_BACKUP_DIR_ENV_VAR = "GATEWAY_BACKUP_DIR"
_DUMP_NAME = "gateway.dump"


@dataclass(frozen=True)
class BackupResult:
    """A completed backup: manifest location and output facts."""

    manifest_path: Path
    created_at: datetime
    dump_file_name: str
    sha256: str
    size_bytes: int
    database_name: str
    alembic_version: str
    pg_dump_major: int
    server_version_num: int


def resolve_pg_dump(explicit: str | None) -> str:
    """Locate the pg_dump binary: CLI argument, then the
    GATEWAY_PG_DUMP_BIN environment variable, then pg_dump on PATH.

    The shipped app image does not bundle pg_dump (see the Backup section
    of docs/content/operations/database.md): run the producer where a
    compatible client is installed, or point GATEWAY_PG_DUMP_BIN (or
    --pg-dump-bin) at one. The binary major must be >= the server major
    (checked before anything is published).
    """
    from quoin_backup import resolve_pg_dump as _resolve_pg_dump

    return _resolve_pg_dump(explicit, env_var=_PG_DUMP_ENV_VAR)


def resolve_output_dir(explicit: Path | None) -> Path:
    """Where backup sets are written: CLI argument, then
    GATEWAY_BACKUP_DIR, then <cwd>/data/backups (all operator
    configured; no path is baked into the application)."""
    from quoin_backup import resolve_output_dir as _resolve_output_dir

    return _resolve_output_dir(
        explicit,
        env_var=_BACKUP_DIR_ENV_VAR,
        default=Path.cwd() / "data" / "backups",
    )


def _configured_database_url() -> str:
    """Read and validate ONLY MCP_GATEWAY_DATABASE_URL.

    MCP_GATEWAY_MASTER_KEY is deliberately never read here: the producer needs
    the DSN to reach the database, and the master key must stay in separate
    custody (recorded by name in the manifest only). Validation errors name
    the variable only and never echo the raw DSN or its password.
    """
    try:
        return load_database_url(os.environ.get(DATABASE_URL_ENV))
    except SecretsError as exc:
        raise BackupError(f"{exc}; or pass a database_url to the producer API") from None


async def _read_database_facts_async(
    database_url: str, *, password: str | None = None
) -> tuple[str, int]:
    """Return (alembic_version, server_version_num) read from the database.

    Fails closed: an unreadable, unstamped or multiply stamped
    alembic_version means the dump schema version cannot be recorded, so
    no backup is produced.
    """
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            try:
                rows = (
                    await conn.execute(text("SELECT version_num FROM alembic_version"))
                ).fetchall()
            except SQLAlchemyError as exc:
                raise BackupError(
                    "could not read alembic_version from the database "
                    "(is this an initialized gateway database?): "
                    f"{redact_secret(str(exc), password)}"
                ) from exc
            if len(rows) != 1:
                raise BackupError(
                    "expected exactly one alembic_version stamp, "
                    f"found {len(rows)}; refusing to back up an unstamped "
                    "or multiply stamped database"
                )
            alembic_version = str(rows[0][0])
            try:
                version_num = (
                    await conn.execute(text("SELECT current_setting('server_version_num')"))
                ).scalar_one()
            except SQLAlchemyError as exc:
                raise BackupError(
                    "could not read the server version from the database: "
                    f"{redact_secret(str(exc), password)}"
                ) from exc
            return alembic_version, int(str(version_num))
    except BackupError:
        raise
    except SQLAlchemyError as exc:
        raise BackupError(
            f"could not read database facts for the manifest: {redact_secret(str(exc), password)}"
        ) from exc
    finally:
        await engine.dispose()


def _read_database_facts(database_url: str, *, password: str | None = None) -> tuple[str, int]:
    """Synchronous wrapper around the async facts read (the CLI/module
    entrypoints are synchronous; a running event loop is a caller bug)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise BackupError(
            "backup must run from synchronous code (no running event loop); "
            "invoke it through the CLI instead"
        )
    return asyncio.run(_read_database_facts_async(database_url, password=password))


def _facts_and_url(database_url: str) -> tuple[DatabaseFacts, str]:
    """Parse connection facts once and build the async URL for the facts read.

    quoin-backup owns the DSN facts (and keeps the password out of reprs).
    SQLAlchemy remains only because the facts read is the gateway's own DB
    layer; a sync-only driver spelling is normalized to asyncpg there.
    """
    facts = DatabaseFacts.from_dsn(database_url)
    try:
        url = make_url(database_url)
    except ArgumentError, TypeError, ValueError:
        raise BackupError(
            "could not parse the configured database_url; set "
            f"{DATABASE_URL_ENV} to a valid PostgreSQL DSN"
        ) from None
    if "+psycopg" in url.drivername:
        url = url.set(drivername="postgresql+asyncpg")
    return facts, url.render_as_string(hide_password=False)


def _scrubbed_runner(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` that keeps gateway bootstrap secrets out of the child.

    quoin-backup accepts a runner precisely so the host keeps this policy:
    the pg_dump ``--version`` probe gets the scrubbed environment (master
    keys and the raw DB DSN removed, intentionally-set PG* variables kept),
    while a caller-supplied env (the dump run's scrubbed env + PGPASSWORD) is
    used as-is.
    """
    kwargs.setdefault("env", scrub_gateway_env())
    return subprocess.run(*args, **kwargs)


def _separate_custody() -> tuple[SeparateCustodyItem, ...]:
    """Manifest notes for items that must be backed up apart from the set."""
    return (
        SeparateCustodyItem(
            name="MCP_GATEWAY_MASTER_KEY",
            kind="environment-variable",
            note=(
                "Seals every encrypted secret inside the dump (the "
                "app_secrets rows and the encrypted MCP env values). "
                "Back up separately from the backup set; a dump "
                "restored without this key fails closed at config "
                "load (boot aborts) until the same key is exported "
                "for the restored instance, because its secrets "
                "cannot be decrypted. The producer never reads or "
                "copies the value; it is recorded by name only."
            ),
        ),
        SeparateCustodyItem(
            name="MCP_GATEWAY_DATABASE_URL",
            kind="environment-variable",
            note=(
                "Contains the database credential. The restored "
                "instance needs its own MCP_GATEWAY_DATABASE_URL "
                "pointing at the restored database (with the same "
                "MCP_GATEWAY_MASTER_KEY above) before it can boot. "
                "Contents are never written to backup output by the "
                "producer."
            ),
        ),
    )


def _manifest_extras(
    *,
    database_name: str,
    alembic_version: str,
    server_version_num: int,
    pg_dump_major: int,
) -> Any:
    """Host payload fields merged into the package manifest envelope."""

    def extras(_context: ManifestContext) -> Mapping[str, Any]:
        return {
            "database": {
                "name": database_name,
                "alembic_version": alembic_version,
                "server_version_num": server_version_num,
                "pg_dump_major": pg_dump_major,
            },
            "excluded_filesystem_state": [
                {
                    "name": "audit_spool_dir (Settings)",
                    "disposition": "excluded",
                    "reason": (
                        "Transient per-replica replay buffer for audit rows "
                        "that have not reached ClickHouse yet; transient by "
                        "design and not a backup store. Rows still only in "
                        "the spool at backup time are outside this set."
                    ),
                },
                {
                    "name": "mcp_env_dir (Settings)",
                    "disposition": "excluded",
                    "reason": (
                        "Transient per-launch env files (deleted right after "
                        "each MCP container launch); regenerated from the "
                        "mcps rows in the dump at the next launch."
                    ),
                },
                {
                    "name": "CA bundle file (ca_bundle_path / ca_bundle_volume settings)",
                    "disposition": "excluded",
                    "reason": (
                        "Derived at boot from the trusted_cas rows, which "
                        "are in the dump; regenerated on the restored "
                        "instance, so the file itself is not backed up."
                    ),
                },
            ],
            "clickhouse": {
                "in_dump": False,
                "note": (
                    "Audit rows live only in ClickHouse and are not part of "
                    "this logical dump. Retention is bounded by the audit "
                    "TTL (code default 90 days); whether audit history "
                    "beyond that window must survive a disaster is an "
                    "operator decision (accept loss under the TTL, or "
                    "replicate/back up ClickHouse separately). See the "
                    "restore docs."
                ),
            },
        }

    return extras


def create_backup(
    output_dir: Path,
    *,
    pg_dump_bin: str | None = None,
    now: datetime | None = None,
    database_url: str | None = None,
) -> BackupResult:
    """Dump the configured database into output_dir plus a manifest.

    Writes <stamp>-gateway.dump and <stamp>-manifest.json (UTC stamp).
    The dump is staged under a temporary name and renamed into place;
    the manifest is renamed last, so a set without a manifest is
    incomplete and must not be restored. On any failure this run's
    staged and already-published files are removed and BackupError is
    raised. Earlier sets are never overwritten. The database URL
    defaults to MCP_GATEWAY_DATABASE_URL; tests may pass database_url
    directly.
    """
    binary = resolve_pg_dump(pg_dump_bin)
    url_text = database_url if database_url is not None else _configured_database_url()
    facts, facts_url = _facts_and_url(url_text)
    alembic_version, server_version_num = _read_database_facts(facts_url, password=facts.password)
    pg_dump_major = check_pg_dump_major(
        binary,
        server_version_num,
        env_var=_PG_DUMP_ENV_VAR,
        secret=facts.password,
        runner=_scrubbed_runner,
    )

    result = create_producer_backup(
        output_dir,
        facts=facts,
        app_version=__version__,
        method=_METHOD,
        pg_dump_bin=binary,
        pg_dump_env_var=_PG_DUMP_ENV_VAR,
        dump_name=_DUMP_NAME,
        manifest_format_version=_MANIFEST_FORMAT_VERSION,
        separate_custody=_separate_custody(),
        manifest_extras=_manifest_extras(
            database_name=facts.database,
            alembic_version=alembic_version,
            server_version_num=server_version_num,
            pg_dump_major=pg_dump_major,
        ),
        now=now,
        environ=scrub_gateway_env(),
        runner=_scrubbed_runner,
    )
    return BackupResult(
        manifest_path=result.manifest_path,
        created_at=result.created_at,
        dump_file_name=result.dump.path.name,
        sha256=result.dump.sha256,
        size_bytes=result.dump.size_bytes,
        database_name=facts.database,
        alembic_version=alembic_version,
        pg_dump_major=pg_dump_major,
        server_version_num=server_version_num,
    )


def run_backup(
    output_dir: Path | None,
    pg_dump_bin: str | None,
    *,
    database_url: str | None = None,
) -> int:
    """CLI body shared by python -m mcp_gateway.backup and the cli backup command."""
    try:
        result = create_backup(
            resolve_output_dir(output_dir),
            pg_dump_bin=pg_dump_bin,
            database_url=database_url,
        )
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"Backup complete: {result.manifest_path}")
    print(f"  {result.dump_file_name} ({result.size_bytes} bytes, sha256 {result.sha256})")
    print(f"  database {result.database_name} at alembic {result.alembic_version}")
    return 0


def _parser() -> argparse.ArgumentParser:
    from quoin_backup import build_parser

    return build_parser(
        prog="python -m mcp_gateway.backup",
        description=(
            "Write a consistent pg_dump -Fc dump of the configured gateway "
            "database plus a JSON manifest to the output directory, while "
            "the app keeps running. Scheduling, encryption and off-host "
            "shipping of the finished set are operator tooling."
        ),
        pg_dump_env_var=_PG_DUMP_ENV_VAR,
        backup_dir_env_var=_BACKUP_DIR_ENV_VAR,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return run_backup(args.output_dir, args.pg_dump_bin)


if __name__ == "__main__":
    raise SystemExit(main())
