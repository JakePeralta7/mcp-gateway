"""ADR 0020 ratchet: the generic backup producer helpers come from quoin-backup.

The package owns pg_dump discovery, DSN facts, argv/env, staging, hashing and
the manifest envelope. The gateway keeps its environment-variable names, its
SQLAlchemy facts read, its manifest payload extras and its restore docs. This
test fails if a duplicated helper grows back or the pin moves without a
deliberate update here.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import quoin_backup

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src" / "mcp_gateway"
PYPROJECT = ROOT / "pyproject.toml"
LOCKFILE = ROOT / "uv.lock"

PIN = "quoin-backup==0.1.0"
PINNED_VERSION = "0.1.0"

REQUIRED_SYMBOLS = {
    "BackupError",
    "DatabaseFacts",
    "ManifestContext",
    "SeparateCustodyItem",
    "check_pg_dump_major",
    "create_backup",
    "redact_secret",
}

# Helpers the module used to own locally; quoin-backup now implements them.
FORBIDDEN_LOCAL_DEFINITIONS = {
    "_pg_dump_argv",
    "_hash_file",
    "_redact",
    "_pg_dump_major",
    "_check_pg_dump_major",
}

_NOW = datetime(2026, 12, 15, 1, 2, 3, 456789, tzinfo=UTC)
_DB_PASSWORD = "p@ss:w/rd!sentinel"


def _source() -> str:
    return (SOURCE_ROOT / "backup.py").read_text(encoding="utf-8")


def _tree() -> ast.Module:
    return ast.parse(_source(), filename="backup.py")


def _imported_quoin_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("quoin_backup")
        ):
            symbols.update(alias.name for alias in node.names)
    return symbols


def test_dependency_is_the_exact_reviewed_pin() -> None:
    assert PIN in PYPROJECT.read_text(encoding="utf-8")
    lock = LOCKFILE.read_text(encoding="utf-8")
    assert re.search(r'name = "quoin-backup"\r?\nversion = "0\.1\.0"', lock)
    assert 'specifier = "==0.1.0"' in lock


def test_installed_package_is_the_pinned_version() -> None:
    assert quoin_backup.__version__ == PINNED_VERSION


def test_module_uses_the_shared_symbols() -> None:
    assert REQUIRED_SYMBOLS <= _imported_quoin_symbols(_tree())


def test_module_does_not_redefine_shared_helpers() -> None:
    defined = {
        node.name
        for node in ast.walk(_tree())
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not (defined & FORBIDDEN_LOCAL_DEFINITIONS)
    # The host-owned pieces are still here.
    assert {"_read_database_facts", "create_backup", "run_backup"} <= defined


def test_backup_error_is_the_package_type() -> None:
    from mcp_gateway.backup import BackupError

    assert BackupError is quoin_backup.BackupError


def test_dsn_facts_match_the_package_contract() -> None:
    from urllib.parse import quote

    from mcp_gateway.backup import _facts_and_url

    dsn = f"postgresql+asyncpg://backupuser:{quote(_DB_PASSWORD, safe='')}@db.invalid:5544/gwtest"
    facts, facts_url = _facts_and_url(dsn)
    assert (facts.host, facts.port, facts.username, facts.database) == (
        "db.invalid",
        5544,
        "backupuser",
        "gwtest",
    )
    assert facts.password == _DB_PASSWORD
    # The password is never part of a repr or a rendered message.
    assert _DB_PASSWORD not in repr(facts)
    assert _DB_PASSWORD not in facts.safe_dsn
    assert facts_url.startswith("postgresql+asyncpg://")


def test_redaction_matches_the_package_contract() -> None:
    from urllib.parse import quote

    from mcp_gateway.backup import redact_secret

    raw = f"boom raw={_DB_PASSWORD}"
    quoted = f"quoted={quote(_DB_PASSWORD, safe='')}"
    mixed = f"mixed={quote(_DB_PASSWORD, safe='').replace('%', '%').lower()}"
    for text in (raw, quoted, mixed):
        redacted = redact_secret(text, _DB_PASSWORD)
        assert _DB_PASSWORD not in redacted
        assert "***" in redacted


def _install_stub_pg_dump(monkeypatch) -> None:
    def fake_run(argv, env=None, capture_output=None, text=None, check=None, stdin=None):  # noqa: A002
        if len(argv) > 1 and argv[1] == "--version":
            return subprocess.CompletedProcess(
                argv, 0, stdout="pg_dump (PostgreSQL) 18.1\n", stderr=""
            )
        target = Path(argv[argv.index("-f") + 1])
        target.write_bytes(b"PGDMP-parity-payload")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(quoin_backup.discovery.shutil, "which", lambda _name: "/fake/pg_dump")
    import mcp_gateway.backup as backup_mod

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)


def _stub_facts(monkeypatch) -> None:
    import mcp_gateway.backup as backup_mod

    monkeypatch.setattr(
        backup_mod,
        "_read_database_facts",
        lambda _url, **_kw: ("0007_test_head", 180004),
    )


def test_manifest_envelope_and_dump_hash_match_quoin_backup_contract(tmp_path, monkeypatch):
    from mcp_gateway import __version__
    from mcp_gateway.backup import create_backup

    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    dsn = "postgresql+asyncpg://backupuser:pw@db.invalid:5544/gwtest"
    result = create_backup(tmp_path / "out", pg_dump_bin="pg_dump", now=_NOW, database_url=dsn)

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    envelope = quoin_backup.ManifestEnvelope(
        app_version=__version__,
        method="pg_dump -Fc (custom format)",
        format_version=1,
        separate_custody=tuple(
            quoin_backup.SeparateCustodyItem(**item) for item in manifest["separate_custody"]
        ),
    ).as_dict(_NOW)
    for key, value in envelope.items():
        assert manifest[key] == value, key
    assert quoin_backup.manifest_json(manifest) == result.manifest_path.read_text(encoding="utf-8")
    dump_path = result.manifest_path.parent / result.dump_file_name
    assert quoin_backup.hash_file(dump_path).sha256 == manifest["dump"]["sha256"]
    # Gateway extras stay host-owned and unchanged.
    assert manifest["database"]["name"] == "gwtest"
    assert manifest["clickhouse"]["in_dump"] is False
    assert any(item["name"] == "MCP_GATEWAY_MASTER_KEY" for item in manifest["separate_custody"])


def test_gateway_manifest_matches_quoin_backup_producer_for_same_fixture(tmp_path, monkeypatch):
    from mcp_gateway import __version__
    from mcp_gateway.backup import create_backup

    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    dsn = "postgresql+asyncpg://backupuser:pw@db.invalid:5544/gwtest"
    host = create_backup(tmp_path / "host", pg_dump_bin="pg_dump", now=_NOW, database_url=dsn)
    package = quoin_backup.create_backup(
        tmp_path / "package",
        facts=quoin_backup.DatabaseFacts.from_dsn(dsn),
        app_version=__version__,
        method="pg_dump -Fc (custom format)",
        pg_dump_bin="pg_dump",
        pg_dump_env_var="GATEWAY_PG_DUMP_BIN",
        dump_name="gateway.dump",
        manifest_format_version=1,
        now=_NOW,
        environ=os.environ,
        runner=subprocess.run,
    )
    host_manifest = json.loads(host.manifest_path.read_text(encoding="utf-8"))
    package_manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert host_manifest["dump"] == package_manifest["dump"]
    assert host.sha256 == package.dump.sha256
    for key in ("format_version", "app_version", "created_at", "method"):
        assert host_manifest[key] == package_manifest[key]
