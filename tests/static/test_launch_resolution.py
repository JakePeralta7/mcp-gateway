"""Service-free parity tests for launch-spec and persistence resolution.

The catalog entry named by ``Mcp.catalog_key`` is authoritative for both the
launch spec and persistence; the DB row snapshot (``container_json``,
``persistent``, ``data_path``) is only a fallback for MCPs whose catalog entry
no longer exists. These tests pin that single rule across every surface that
used to resolve it independently (the admin API helpers and the manager).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from mcp_gateway.api.services import _persistence, mcp_cfg
from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps.catalog import get_catalog
from mcp_gateway.mcps.manager import McpManager


def _row(**overrides: object) -> Mcp:
    workspace = Workspace(id=1, name="ws", slug="ws")
    values: dict[str, object] = {
        "id": 1,
        "workspace_id": 1,
        "workspace": workspace,
        "name": "mcp",
        "catalog_key": "memory",
        "container_json": {
            "image": "snapshot/deliberately-different",
            "env": {"MEMORY_FILE_PATH": "snapshot-only.json"},
        },
        "env": {"MEMORY_FILE_PATH": "/custom/memory.json"},
        "transport": "stdio",
        "persistent": False,
        "data_path": None,
        "enabled": True,
    }
    values.update(overrides)
    return Mcp(**values)  # type: ignore[arg-type]


def _manager() -> McpManager:
    return McpManager(runtime=object())  # type: ignore[arg-type]


def test_catalog_backed_row_resolves_from_catalog_not_row_snapshot() -> None:
    row = _row()
    manager = _manager()
    entry = get_catalog("memory")
    assert entry is not None

    cfg = mcp_cfg(row)

    assert cfg.image == entry.image
    assert cfg.image != row.container_json["image"]
    # Stored env overrides the catalog default (plaintext legacy-row shape).
    assert cfg.env["MEMORY_FILE_PATH"] == "/custom/memory.json"
    # The row says non-persistent, the catalog entry is authoritative.
    assert (row.persistent, row.data_path) == (False, None)
    assert _persistence(row) == (True, "/data")
    assert manager._catalog_config(row) == cfg
    assert manager._catalog_persistence(row) == _persistence(row)


def test_non_persistent_catalog_entry_resolves_from_catalog() -> None:
    row = _row(
        catalog_key="time",
        container_json={"image": "snapshot/time"},
        env={},
        persistent=True,
        data_path="/snapshot-data",
    )
    manager = _manager()
    entry = get_catalog("time")
    assert entry is not None

    assert mcp_cfg(row).image == entry.image
    assert mcp_cfg(row).image != row.container_json["image"]
    assert _persistence(row) == (False, None)
    assert manager._catalog_persistence(row) == (False, None)


def test_snapshot_only_row_falls_back_to_snapshot_and_stored_env() -> None:
    row = _row(
        catalog_key="absent-catalog-key",
        container_json={
            "image": "snapshot/only",
            "env": {"FROM_SNAPSHOT": "snapshot", "OVERRIDDEN": "snapshot"},
        },
        env={"OVERRIDDEN": "stored", "FROM_STORAGE": "stored"},
        persistent=True,
        data_path="/snapshot-data",
    )
    manager = _manager()

    assert manager._catalog_config(row) is None
    cfg = mcp_cfg(row)
    assert cfg == manager._container_config(row)
    assert cfg.image == "snapshot/only"
    assert cfg.env == {
        "FROM_SNAPSHOT": "snapshot",
        "OVERRIDDEN": "stored",
        "FROM_STORAGE": "stored",
    }
    assert _persistence(row) == manager._catalog_persistence(row) == (True, "/snapshot-data")


def test_both_surfaces_fall_back_identically_when_catalog_lookup_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row()
    manager = _manager()
    monkeypatch.setattr("mcp_gateway.mcps.launch.get_catalog", lambda key: None)

    assert mcp_cfg(row) == manager._container_config(row)
    assert _persistence(row) == manager._catalog_persistence(row) == (row.persistent, row.data_path)


def test_mcps_router_does_not_import_runtime_adapter_types() -> None:
    """The router maps manager domain errors; runtime types stay in mcps.

    Acceptance criterion for BE-09: ``api/mcps.py`` must not reach into the
    container-runtime adapter surface (it used to import
    ``ImageNotAvailable`` / ``ImagePullFailed``).
    """
    router = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway" / "api" / "mcps.py"
    imported: set[str] = set()
    for node in ast.walk(ast.parse(router.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    offenders = sorted(
        name
        for name in imported
        if name == "mcp_gateway.mcps.runtime" or name.startswith("mcp_gateway.mcps.runtime.")
    )
    assert offenders == []
