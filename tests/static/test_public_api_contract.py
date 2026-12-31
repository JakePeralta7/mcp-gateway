"""The versioned public contract: allowlist-only, bearer-only, pinned IDs.

Service-free: builds the router schema the same way the exporter does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.api.public_contract import (
    PUBLIC_API_PREFIX,
    PUBLIC_OPERATIONS,
    derive_operation_id,
    public_path,
)
from app.auth.api_tokens import is_token_forbidden
from scripts import export_public_api

ROOT = Path(__file__).resolve().parents[2]


def _contract() -> dict:
    return json.loads((ROOT / "contracts/openapi-v1.json").read_text(encoding="utf-8"))


def test_public_contract_and_ratchet_are_current() -> None:
    assert export_public_api.contract_drift(ROOT / "contracts/openapi-v1.json") == []


def test_allowlist_has_no_forbidden_family() -> None:
    for method, path in PUBLIC_OPERATIONS:
        assert not is_token_forbidden(method, path), f"{method} {path}"
        assert "/users" not in path
        assert "/approvals" not in path
        assert not path.endswith(("/rotate-key", "/rotate-token", "/rotate-credential"))


def test_allowlist_omits_admin_credential_and_catalog_surfaces() -> None:
    keys = {f"{method} {path}" for method, path in PUBLIC_OPERATIONS}
    for forbidden in (
        "POST /api/admin/agents",
        "POST /api/user/agents",
        "POST /api/admin/skills",
        "POST /api/admin/skills/sources",
        "PUT /api/admin/skills/sources/{source_id}",
        "POST /api/admin/mcps",
        "PUT /api/admin/mcps/{mcp_id}",
        "GET /api/admin/mcp-catalog",
        "GET /api/admin/mcps/catalog",
        "DELETE /api/admin/groups/{group_id}",
        "DELETE /api/admin/groups/{group_id}/members/{user_id}",
        "GET /api/health",
    ):
        assert forbidden not in keys, forbidden


def test_contract_is_bearer_only_and_versioned() -> None:
    contract = _contract()
    assert contract["components"]["securitySchemes"].keys() == {"bearerAuth"}
    assert contract["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    ids: list[str] = []
    for path, item in contract["paths"].items():
        assert path.startswith(PUBLIC_API_PREFIX + "/"), path
        for method, operation in item.items():
            assert method in {"get", "post", "put", "patch", "delete"}, (path, method)
            assert operation["security"] == [{"bearerAuth": []}], (method, path)
            ids.append(operation["operationId"])
    assert len(ids) == len(set(ids))
    assert len(ids) == len(PUBLIC_OPERATIONS)


def test_operation_ids_are_pinned_and_match_paths() -> None:
    pinned = json.loads((ROOT / "contracts/operation-ids.json").read_text(encoding="utf-8"))
    assert set(pinned) == {f"{method} {path}" for method, path in PUBLIC_OPERATIONS}
    for key, operation_id in pinned.items():
        assert operation_id == pinned[key]
        assert operation_id
    # Re-derivation is deterministic; renames require a deliberate ratchet edit.
    method, path = next(iter(pinned)).split(" ", 1)
    assert derive_operation_id(method, path) == pinned[f"{method} {path}"]


def test_public_path_remap() -> None:
    assert public_path("/api/admin/agents") == "/api/v1/admin/agents"
    assert public_path("/api/health") == "/api/v1/health"


def _schema_refs(node: object, refs: set[str]) -> set[str]:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            refs.add(ref.removeprefix("#/components/schemas/"))
        for value in node.values():
            _schema_refs(value, refs)
    elif isinstance(node, list):
        for value in node:
            _schema_refs(value, refs)
    return refs


def test_component_schemas_are_pruned_to_referenced_ones() -> None:
    contract = _contract()
    schemas = contract["components"]["schemas"]
    pending = _schema_refs(list(contract["paths"].values()), set())
    kept: set[str] = set()
    while pending - kept:
        name = (pending - kept).pop()
        kept.add(name)
        pending |= _schema_refs(schemas[name], set())
    assert set(schemas) == kept


def test_the_public_contract_rejects_an_unknown_schema_reference() -> None:
    from scripts import export_openapi
    from scripts.bootstrap_env import temporary_bootstrap

    with temporary_bootstrap():
        internal = export_openapi.build_schema()
    operation = internal["paths"]["/api/me"]["get"]
    operation["responses"]["200"]["content"]["application/json"]["schema"] = {
        "$ref": "#/components/schemas/DoesNotExist"
    }
    with pytest.raises(ValueError, match="unknown schema 'DoesNotExist'"):
        export_public_api.build_public_contract(internal, None)
