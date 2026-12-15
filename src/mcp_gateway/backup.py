"""Consistent logical backup producer: pg_dump -Fc plus a manifest.

Runs pg_dump (custom format) against the configured gateway database and
writes a timestamped dump plus a JSON manifest into an operator-configured
output directory, while the application keeps running. Scheduling,
encryption and off-host shipping of the finished set are deliberately not
done here: they belong to whatever external backup tooling the operator
runs, and this module only defines the producer contract such tooling
picks up. See docs/content/operations/database.md ("Backup").

Consistency: pg_dump takes a single-transaction snapshot (repeatable
read), so the dump is internally consistent at one point in time and the
app may stay live; concurrent writes simply appear or not as a whole.

Key custody is enforced by design: the database password (parsed from the
bootstrap database_url) is passed to pg_dump through the PGPASSWORD
environment variable only -- never argv, manifests or logs -- and error
text is scrubbed of the password in both raw and percent-encoded forms.
The producer reads only the database_url value from bootstrap.toml; the
[bootstrap].master_key value that seals the encrypted secrets inside the
dump is never read, copied or written by this module. The manifest
records separate-custody items by name only. A dump without that master
key cannot decrypt the app_secrets rows or the encrypted MCP env values
it contains (see mcp_gateway.secrets), so the pair must be backed up
together, in separate custody.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from mcp_gateway import __version__

_MANIFEST_FORMAT_VERSION = 1
_METHOD = "pg_dump -Fc (custom format)"
_PG_DUMP_ENV_VAR = "GATEWAY_PG_DUMP_BIN"
_BACKUP_DIR_ENV_VAR = "GATEWAY_BACKUP_DIR"
_BOOTSTRAP_ENV_VAR = "MCP_GATEWAY_BOOTSTRAP"
_PG_DUMP_VERSION_RE = re.compile(r"pg_dump \(PostgreSQL\) (\d+)")


class BackupError(Exception):
    """A backup run failed; no complete backup set was produced."""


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
    candidate = explicit or os.environ.get(_PG_DUMP_ENV_VAR) or "pg_dump"
    resolved = shutil.which(candidate)
    if resolved is None:
        raise BackupError(
            f"pg_dump binary not found: {candidate!r}. Install a postgresql-client "
            f"matching the server major, or set {_PG_DUMP_ENV_VAR} "
            "(or --pg-dump-bin) to a pg_dump binary."
        )
    return resolved


def resolve_output_dir(explicit: Path | None) -> Path:
    """Where backup sets are written: CLI argument, then
    GATEWAY_BACKUP_DIR, then <cwd>/data/backups (all operator
    configured; no path is baked into the application)."""
    if explicit is not None:
        return explicit
    configured = os.environ.get(_BACKUP_DIR_ENV_VAR)
    if configured:
        return Path(configured)
    return Path.cwd() / "data" / "backups"


def _bootstrap_path() -> Path:
    return Path(os.environ.get(_BOOTSTRAP_ENV_VAR) or "bootstrap.toml")


def _bootstrap_database_url() -> str:
    """Read ONLY [bootstrap].database_url from the bootstrap file.

    The [bootstrap].master_key value in the same file is deliberately
    never read here: the producer needs the DSN to reach the database,
    and the master key must stay in separate custody (recorded by name
    in the manifest only). Raises BackupError with file contents kept
    out of the message when the DSN cannot be obtained.
    """
    path = _bootstrap_path()
    if not path.is_file():
        raise BackupError(
            f"bootstrap file not found: {path}. Point {_BOOTSTRAP_ENV_VAR} at the "
            "deployment bootstrap file (it must contain [bootstrap].database_url), "
            "or pass a database_url to the producer API."
        )
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BackupError(f"could not parse bootstrap file {path}: {exc}") from exc
    section = parsed.get("bootstrap", {}) if isinstance(parsed, dict) else {}
    url = section.get("database_url") if isinstance(section, dict) else None
    if not isinstance(url, str) or not url:
        raise BackupError(
            f"bootstrap file {path} has no [bootstrap].database_url; "
            "the producer needs the database DSN to back up"
        )
    return url


def _redact(text_value: str, *secrets: str | None) -> str:
    """Scrub credentials out of error text before it reaches logs/stderr.

    Covers the raw password and its percent-encoded form (the shape it
    takes inside a database URL), longest first so a shorter form can
    never partially eat a longer match.
    """
    forms: set[str] = set()
    for secret in secrets:
        if not secret:
            continue
        forms.add(secret)
        forms.add(quote(secret, safe=""))
    for form in sorted(forms, key=len, reverse=True):
        text_value = text_value.replace(form, "***")
    return text_value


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
                    f"{_redact(str(exc), password)}"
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
                    f"{_redact(str(exc), password)}"
                ) from exc
            return alembic_version, int(str(version_num))
    except BackupError:
        raise
    except SQLAlchemyError as exc:
        raise BackupError(
            f"could not read database facts for the manifest: {_redact(str(exc), password)}"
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


def _pg_dump_major(binary: str, *, password: str | None = None) -> int:
    """Major version of the pg_dump binary, parsed from ``--version``."""
    try:
        completed = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise BackupError(f"could not run pg_dump ({binary}): {exc}") from exc
    if completed.returncode != 0:
        detail = _redact((completed.stderr or completed.stdout).strip(), password)
        raise BackupError(
            f"pg_dump --version failed with exit code {completed.returncode}"
            + (f": {detail}" if detail else "")
        )
    match = _PG_DUMP_VERSION_RE.search(completed.stdout) or _PG_DUMP_VERSION_RE.search(
        completed.stderr
    )
    if match is None:
        shown = _redact(completed.stdout.strip(), password)
        raise BackupError(f"could not parse pg_dump version from --version output: {shown!r}")
    return int(match.group(1))


def _check_pg_dump_major(
    binary: str, server_version_num: int, *, password: str | None = None
) -> int:
    """Fail loudly when pg_dump is older than the server major.

    pg_dump refuses to dump a server newer than itself ("server version
    mismatch"); checking up front turns that into a clear producer error
    before anything is published, instead of a mid-run dump failure.
    A newer pg_dump may dump an older server, so only lagging fails.
    """
    server_major = server_version_num // 10000
    dump_major = _pg_dump_major(binary, password=password)
    if dump_major < server_major:
        raise BackupError(
            f"pg_dump major version {dump_major} cannot dump server major "
            f"{server_major} (pg_dump major must be >= the server major). "
            f"Point --pg-dump-bin (or {_PG_DUMP_ENV_VAR}) at a pg_dump "
            f"{server_major} or newer, or run the producer where one is installed."
        )
    return dump_major


def _pg_dump_argv(
    binary: str,
    staged_path: Path,
    *,
    host: str | None,
    port: int | None,
    username: str | None,
    database_name: str,
) -> list[str]:
    """Build the pg_dump argv. Credentials ride in PGPASSWORD (the
    environment), never in argv, so ps output and error messages that
    echo the command cannot leak the database password."""
    argv = [binary, "-Fc"]
    if host:
        argv += ["-h", host]
    if port is not None:
        argv += ["-p", str(port)]
    if username:
        argv += ["-U", username]
    argv += ["-d", database_name, "-f", str(staged_path)]
    return argv


def _hash_file(path: Path) -> tuple[str, int]:
    """SHA-256 hex digest and byte size of an already-closed file."""
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise BackupError(f"could not read backup file {path.name}: {exc}") from exc
    return digest.hexdigest(), size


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
    staged and already-renamed files are removed and BackupError is
    raised. Earlier sets are never overwritten. The database URL
    defaults to [bootstrap].database_url from the bootstrap file (only
    that value is read from the file); tests may pass database_url
    directly.
    """
    created = now if now is not None else datetime.now(UTC)
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    created = created.astimezone(UTC)

    binary = resolve_pg_dump(pg_dump_bin)
    url_text = database_url if database_url is not None else _bootstrap_database_url()
    try:
        url = make_url(url_text)
    except Exception as exc:
        raise BackupError(
            f"could not parse the configured database_url: {_redact(str(exc), url_text)}"
        ) from exc
    if url.get_dialect().name != "postgresql":
        raise BackupError(
            "the backup producer requires a PostgreSQL database_url "
            f"(got driver {url.drivername!r}); refusing to back up"
        )
    db_name = url.database
    if not db_name:
        raise BackupError("the configured database_url names no database; refusing to back up")
    db_password = url.password
    # The facts read uses the async driver; normalize sync-only driver
    # spellings so a deployment DSN written for another tool still works.
    facts_url = url
    if "+psycopg" in facts_url.drivername:
        facts_url = facts_url.set(drivername="postgresql+asyncpg")
    facts_text = facts_url.render_as_string(hide_password=False)
    alembic_version, server_version_num = _read_database_facts(facts_text, password=db_password)
    pg_dump_major = _check_pg_dump_major(binary, server_version_num, password=db_password)

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"could not create backup output directory {output_dir}: {exc}") from exc
    if not output_dir.is_dir():
        raise BackupError(f"backup output path is not a directory: {output_dir}")

    stamp = created.strftime("%Y%m%dT%H%M%S-%fZ")
    # A re-run inside the same microsecond (or a forced now) must never
    # clobber an earlier set.
    run_stamp = stamp
    suffix = 0
    while (output_dir / f"{run_stamp}-manifest.json").exists() or (
        output_dir / f"{run_stamp}-gateway.dump"
    ).exists():
        suffix += 1
        run_stamp = f"{stamp}-{suffix}"

    dump_path = output_dir / f"{run_stamp}-gateway.dump"
    manifest_path = output_dir / f"{run_stamp}-manifest.json"
    staged_dump = output_dir / f".{dump_path.name}.tmp"
    staged_manifest = output_dir / f".{manifest_path.name}.tmp"
    published: list[Path] = []
    try:
        argv = _pg_dump_argv(
            binary,
            staged_dump,
            host=url.host,
            port=url.port,
            username=url.username,
            database_name=db_name,
        )
        env = dict(os.environ)
        if db_password:
            env["PGPASSWORD"] = db_password
        try:
            completed = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise BackupError(f"could not run pg_dump ({binary}): {exc}") from exc
        if completed.returncode != 0:
            detail = _redact(completed.stderr.strip(), db_password)
            raise BackupError(
                f"pg_dump failed with exit code {completed.returncode}"
                + (f": {detail}" if detail else "")
            )
        if not staged_dump.is_file():
            raise BackupError("pg_dump exited 0 but produced no dump file")
        digest, size = _hash_file(staged_dump)
        if size == 0:
            raise BackupError("pg_dump produced an empty dump file")
        os.replace(staged_dump, dump_path)
        published.append(dump_path)

        manifest = {
            "format_version": _MANIFEST_FORMAT_VERSION,
            "app_version": __version__,
            "created_at": created.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "method": _METHOD,
            "database": {
                "name": db_name,
                "alembic_version": alembic_version,
                "server_version_num": server_version_num,
                "pg_dump_major": pg_dump_major,
            },
            "dump": {"file": dump_path.name, "sha256": digest, "size_bytes": size},
            "separate_custody": [
                {
                    "name": "bootstrap.toml [bootstrap].master_key",
                    "kind": "bootstrap-file-value",
                    "note": (
                        "Seals every encrypted secret inside the dump (the "
                        "app_secrets rows and the encrypted MCP env values). "
                        "Back up separately from the backup set; a dump "
                        "restored without this key fails closed at config "
                        "load (boot aborts) until the same key is placed "
                        "next to the restored database_url, because its "
                        "secrets cannot be decrypted. The producer never "
                        "copies the value; it is recorded by name only."
                    ),
                },
                {
                    "name": "bootstrap.toml [bootstrap].database_url",
                    "kind": "bootstrap-file-value",
                    "note": (
                        "Contains the database credential. The restored "
                        "instance needs its own database_url pointing at the "
                        "restored database (with the same master_key above) "
                        "before it can boot. Contents are never written to "
                        "backup output by the producer."
                    ),
                },
            ],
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
        with staged_manifest.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)
            handle.write("\n")
        os.replace(staged_manifest, manifest_path)
        published.append(manifest_path)
    except BaseException as exc:
        # Manifest-last + this cleanup: a failed run leaves nothing behind
        # that could be mistaken for a complete backup.
        for partial in [staged_dump, staged_manifest, *published]:
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)
        if isinstance(exc, BackupError):
            raise
        if isinstance(exc, OSError):
            raise BackupError(f"backup failed: {exc}") from exc
        raise

    return BackupResult(
        manifest_path=manifest_path,
        created_at=created,
        dump_file_name=dump_path.name,
        sha256=digest,
        size_bytes=size,
        database_name=db_name,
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
    parser = argparse.ArgumentParser(
        prog="python -m mcp_gateway.backup",
        description=(
            "Write a consistent pg_dump -Fc dump of the configured gateway "
            "database plus a JSON manifest to the output directory, while "
            "the app keeps running. Scheduling, encryption and off-host "
            "shipping of the finished set are operator tooling."
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help=(f"backup output directory (default: {_BACKUP_DIR_ENV_VAR}, else <cwd>/data/backups)"),
    )
    parser.add_argument(
        "--pg-dump-bin",
        default=None,
        help=(
            f"pg_dump binary to run (default: {_PG_DUMP_ENV_VAR}, "
            "else pg_dump on PATH; major must be >= the server major)"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return run_backup(args.output_dir, args.pg_dump_bin)


if __name__ == "__main__":
    raise SystemExit(main())
