"""Parity between the runtime and DB-backed admin MCP catalog responses.

``McpCatalogEntryOut`` (the runtime catalog response in
``api/schemas/mcps.py``) is the single field source for
``CatalogEntryOut`` (the DB-backed admin catalog response in
``api/schemas/catalog.py``). The DB-backed model only adds catalog-store
metadata; every shared field must keep an identical JSON-schema entry and the
emitted ``required`` order is part of the wire contract, so the base field
order may not be changed freely.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

import pytest

from mcp_gateway.api import services as api_services
from mcp_gateway.api.schemas import catalog as catalog_schemas
from mcp_gateway.api.schemas.catalog import CatalogEntryOut
from mcp_gateway.api.schemas.mcps import McpCatalogEntryOut
from mcp_gateway.mcps.catalog import EnvVarSpec, McpCatalogEntry

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"

METADATA_FIELDS = {"source", "seed_hash", "drifted", "revision", "updated_at", "updated_by"}

DB_REQUIRED_FIELDS = [
    "key",
    "name",
    "description",
    "image",
    "command",
    "env",
    "persistent",
    "tool_annotations",
    "transport",
    "path",
    "publish",
    "headers",
    "source",
    "revision",
]

RUNTIME_REQUIRED_FIELDS = ["key", "name", "description", "image"]

RUNTIME_GOLDEN = {
    "key": "demo",
    "name": "Demo",
    "description": "d",
    "image": "mcp/demo",
    "command": ["run"],
    "env": [{"name": "TOK", "description": "", "required": True, "default": None, "secret": True}],
    "persistent": True,
    "data_path": "/data",
    "tool_annotations": {"read": {"readOnlyHint": True}},
    "transport": "http",
    "container_port": 8045,
    "path": "/mcp",
    "publish": True,
    "network": "mcp_gateway_net",
    "disable_network": False,
    "headers": {"Authorization": "Bearer literal"},
    "high_privilege": False,
}

METADATA_GOLDEN = {
    **RUNTIME_GOLDEN,
    "source": "db",
    "seed_hash": "abc123",
    "drifted": True,
    "revision": 7,
    "updated_at": "2026-12-19T00:00:00Z",
    "updated_by": "tester",
}

ENTRY = McpCatalogEntry(
    key="demo",
    name="Demo",
    description="d",
    image="mcp/demo",
    command=("run",),
    env=(EnvVarSpec(name="TOK", secret=True),),
    persistent=True,
    data_path="/data",
    tool_annotations={"read": {"readOnlyHint": True}},
    transport="http",
    container_port=8045,
    path="/mcp",
    publish=True,
    network="mcp_gateway_net",
    disable_network=False,
    headers={"Authorization": "Bearer literal"},
    source="db",
    seed_hash="abc123",
    revision=7,
    updated_at="2026-12-19T00:00:00Z",
    updated_by="tester",
)


def test_db_catalog_schema_inherits_the_runtime_catalog_schema() -> None:
    assert issubclass(CatalogEntryOut, McpCatalogEntryOut)


def test_every_shared_field_has_the_same_json_schema() -> None:
    # The DB response re-declares eight shared fields as required, so it
    # intentionally drops the base's ``default`` marker for them; everything
    # else about the property entry (type, title, constraints, refs) must match.
    runtime = McpCatalogEntryOut.model_json_schema()["properties"]
    db = CatalogEntryOut.model_json_schema()["properties"]
    for name in McpCatalogEntryOut.model_fields:
        db_entry = {k: v for k, v in db[name].items() if k != "default"}
        runtime_entry = {k: v for k, v in runtime[name].items() if k != "default"}
        assert db_entry == runtime_entry, name


def test_only_catalog_metadata_is_added() -> None:
    added = set(CatalogEntryOut.model_fields) - set(McpCatalogEntryOut.model_fields)
    assert added == METADATA_FIELDS


def test_db_catalog_required_field_order_is_wire_contract() -> None:
    assert CatalogEntryOut.model_json_schema()["required"] == DB_REQUIRED_FIELDS


def test_runtime_catalog_required_fields_unchanged() -> None:
    assert McpCatalogEntryOut.model_json_schema()["required"] == RUNTIME_REQUIRED_FIELDS


def test_serializer_populates_every_declared_field() -> None:
    entry = McpCatalogEntry(key="demo", name="Demo", description="d", image="mcp/demo")
    runtime = catalog_schemas.catalog_entry_out(entry)
    assert type(runtime) is McpCatalogEntryOut
    assert set(runtime.model_dump()) == set(McpCatalogEntryOut.model_fields)
    admin = catalog_schemas.catalog_entry_out(entry, with_metadata=True)
    assert type(admin) is CatalogEntryOut
    assert set(admin.model_dump()) == set(CatalogEntryOut.model_fields)


def _catalog_entry_out_implementations() -> list[tuple[Path, ast.FunctionDef]]:
    """Every non-overload ``catalog_entry_out`` function definition under src/."""
    implementations: list[tuple[Path, ast.FunctionDef]] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name != "catalog_entry_out":
                continue
            decorators = {
                decorator.id if isinstance(decorator, ast.Name) else getattr(decorator, "attr", "")
                for decorator in node.decorator_list
            }
            # ``@overload`` stubs are signatures, not a second implementation.
            if "overload" not in decorators:
                implementations.append((path, node))
    return implementations


def test_there_is_exactly_one_catalog_serializer_definition() -> None:
    # AST scan: exactly one FunctionDef named catalog_entry_out under src/mcp_gateway.
    # It lives in api/schemas/catalog.py; api.services re-exports the same object.
    implementations = _catalog_entry_out_implementations()
    assert [path.relative_to(SOURCE_ROOT).as_posix() for path, _ in implementations] == [
        "api/schemas/catalog.py"
    ]
    assert api_services.catalog_entry_out is catalog_schemas.catalog_entry_out


def test_runtime_mode_returns_the_runtime_model_with_every_field() -> None:
    out = catalog_schemas.catalog_entry_out(ENTRY)
    assert type(out) is McpCatalogEntryOut
    assert set(out.model_dump()) == set(McpCatalogEntryOut.model_fields)
    # Verbatim base payload: the runtime wire contract must stay byte-identical.
    assert out.model_dump() == RUNTIME_GOLDEN


def test_metadata_mode_returns_the_admin_model_with_every_field() -> None:
    out = catalog_schemas.catalog_entry_out(ENTRY, with_metadata=True, drifted=True)
    assert type(out) is CatalogEntryOut
    assert set(out.model_dump()) == set(CatalogEntryOut.model_fields)
    # Verbatim base payload: the admin wire contract must stay byte-identical.
    assert out.model_dump() == METADATA_GOLDEN
    assert out.drifted is True
    assert (out.source, out.seed_hash, out.revision, out.updated_by) == (
        "db",
        "abc123",
        7,
        "tester",
    )


def test_high_privilege_is_reported_on_both_surfaces() -> None:
    high = replace(ENTRY, high_privilege=True)
    # The runtime surface (re-exported through api.services) used to drop the
    # flag; the DB-backed admin surface always emitted it.
    assert api_services.catalog_entry_out(high).high_privilege is True
    assert catalog_schemas.catalog_entry_out(high).high_privilege is True
    assert catalog_schemas.catalog_entry_out(high, with_metadata=True).high_privilege is True


@pytest.mark.parametrize("with_metadata", [False, True])
def test_strip_headers_only_affects_headers(with_metadata: bool) -> None:
    kwargs = {"with_metadata": True} if with_metadata else {}
    assert catalog_schemas.catalog_entry_out(ENTRY, **kwargs).headers == ENTRY.headers
    assert catalog_schemas.catalog_entry_out(ENTRY, strip_headers=True, **kwargs).headers == {}
