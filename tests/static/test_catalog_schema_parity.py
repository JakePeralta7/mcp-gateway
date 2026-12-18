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

from mcp_gateway.api.schemas.catalog import CatalogEntryOut, catalog_entry_out
from mcp_gateway.api.schemas.mcps import McpCatalogEntryOut
from mcp_gateway.mcps.catalog import McpCatalogEntry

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
    out = catalog_entry_out(entry)
    assert set(out.model_dump()) == set(CatalogEntryOut.model_fields)
