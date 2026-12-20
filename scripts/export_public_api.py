"""Export and check the versioned public API contract (hub ADR 0022).

The public contract is ``/api/v1``, built from the same service-free router
composition as the admin UI snapshot but restricted to the explicit allowlist
in :mod:`mcp_gateway.api.public_contract`. It declares ``bearerAuth`` as its
only security scheme, carries stable explicit operation IDs pinned in
``api/operation-ids.json``, and prunes component schemas to the ones the
allowlisted operations actually reference.

Run after an intentional contract change::

    uv run python scripts/export_public_api.py
    uv run python scripts/export_public_api.py --check
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_OUTPUT = ROOT / "api" / "openapi-v1.json"
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
_OPERATION_FIELDS = (
    "summary",
    "description",
    "tags",
    "parameters",
    "requestBody",
    "responses",
    "deprecated",
)


def ids_output(openapi_output: Path) -> Path:
    return openapi_output.parent / "operation-ids.json"


def _internal_operations(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    operations: dict[str, dict[str, Any]] = {}
    for path, item in (schema.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method in HTTP_METHODS:
            operation = item.get(method)
            if isinstance(operation, dict):
                operations[f"{method.upper()} {path}"] = operation
    return operations


def _schema_refs(node: Any, refs: set[str]) -> set[str]:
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


def _pruned_schemas(
    operations: list[dict[str, Any]], all_schemas: dict[str, Any]
) -> dict[str, Any]:
    pending = _schema_refs(operations, set())
    kept: dict[str, Any] = {}
    while pending:
        name = pending.pop()
        if name in kept:
            continue
        schema = all_schemas.get(name)
        if schema is None:
            raise ValueError(f"public contract references unknown schema {name!r}")
        kept[name] = schema
        pending |= _schema_refs(schema, set()) - kept.keys()
    return dict(sorted(kept.items()))


def build_public_contract(
    internal: dict[str, Any], pinned_ids: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the public schema plus the explicit operation-ID map."""
    from mcp_gateway.api.public_contract import (
        PUBLIC_API_PREFIX,
        PUBLIC_OPERATIONS,
        PUBLIC_SECURITY_SCHEME,
        derive_operation_id,
        public_path,
    )
    from mcp_gateway.auth.api_tokens import is_token_forbidden

    internal_operations = _internal_operations(internal)
    ids: dict[str, str] = {}
    public_operations: list[dict[str, Any]] = []
    paths: dict[str, dict[str, Any]] = {}
    for method, path in PUBLIC_OPERATIONS:
        key = f"{method} {path}"
        if key in ids:
            raise ValueError(f"duplicate public allowlist entry {key}")
        source = internal_operations.get(key)
        if source is None:
            raise ValueError(f"public allowlist names a missing operation: {key}")
        if is_token_forbidden(method, path):
            raise ValueError(f"public allowlist names a token-forbidden operation: {key}")
        operation_id = (pinned_ids or {}).get(key) or derive_operation_id(method, path)
        ids[key] = operation_id
        operation: dict[str, Any] = {
            field: source[field] for field in _OPERATION_FIELDS if field in source
        }
        operation["operationId"] = operation_id
        operation["security"] = [{PUBLIC_SECURITY_SCHEME: []}]
        public_path_template = public_path(path)
        if not public_path_template.startswith(PUBLIC_API_PREFIX):
            raise ValueError(f"public path is not versioned: {public_path_template}")
        paths.setdefault(public_path_template, {})[method.lower()] = operation
        public_operations.append(operation)

    operation_ids = [operation["operationId"] for operation in public_operations]
    if len(operation_ids) != len(set(operation_ids)):
        raise ValueError("public contract has duplicate operation IDs")

    schemes = (internal.get("components") or {}).get("securitySchemes") or {}
    bearer = schemes.get(PUBLIC_SECURITY_SCHEME)
    if not isinstance(bearer, dict):
        raise ValueError(f"internal contract does not declare {PUBLIC_SECURITY_SCHEME}")
    contract: dict[str, Any] = {
        "openapi": internal.get("openapi", "3.1.0"),
        "info": {
            "title": "mcp-gateway Public API",
            "version": "1.0.0",
            "description": (
                "Versioned public API (/api/v1). Bearer API tokens only: "
                "Authorization: Bearer mcpapi_... . Session cookies are not part "
                "of this contract. Tokens can never call token management, the "
                "auth lifecycle, settings/config/secrets, user administration, "
                "approvals, ad-hoc audit SQL, credential creation or rotation, "
                "MCP catalog administration, MCP configuration writes, "
                "skill-source credential writes or group identity mutations."
            ),
        },
        "paths": dict(sorted(paths.items())),
        "components": {
            "schemas": _pruned_schemas(
                public_operations, (internal.get("components") or {}).get("schemas") or {}
            ),
            "securitySchemes": {PUBLIC_SECURITY_SCHEME: bearer},
        },
    }
    return contract, dict(sorted(ids.items()))


def render(contract: dict[str, Any]) -> str:
    return json.dumps(contract, indent=2, sort_keys=True) + "\n"


def render_ids(ids: dict[str, str]) -> str:
    return json.dumps(ids, indent=2, sort_keys=True) + "\n"


def contract_drift(output: Path = DEFAULT_OUTPUT) -> list[str]:
    """Every public-contract or operation-ID ratchet drift message."""
    from scripts import export_openapi as internal_exporter

    with internal_exporter._temporary_bootstrap():
        internal = internal_exporter.build_schema()
    ids_path = ids_output(output)
    pinned: dict[str, str] | None = None
    if ids_path.exists():
        pinned = json.loads(ids_path.read_text(encoding="utf-8"))
    contract, ids = build_public_contract(internal, pinned)
    drift: list[str] = []
    if not output.exists():
        drift.append(f"public API contract missing: {output}")
    elif output.read_text(encoding="utf-8") != render(contract):
        drift.append(
            f"public API contract is stale: {output} "
            "(regenerate with uv run python scripts/export_public_api.py)"
        )
    if not ids_path.exists():
        drift.append(f"public operation-ID ratchet missing: {ids_path}")
    elif json.loads(ids_path.read_text(encoding="utf-8")) != ids:
        drift.append(
            f"public operation-ID ratchet changed: {ids_path} "
            "(deliberate renames only; regenerate and review the diff)"
        )
    return drift


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    if args.check:
        drift = contract_drift(args.output)
        if drift:
            for message in drift:
                print(message)
            return 1
        print("Public API contract and operation-ID ratchet are current.")
        return 0

    from scripts import export_openapi as internal_exporter

    with internal_exporter._temporary_bootstrap():
        internal = internal_exporter.build_schema()
    ids_path = ids_output(args.output)
    pinned: dict[str, str] | None = None
    if ids_path.exists():
        pinned = json.loads(ids_path.read_text(encoding="utf-8"))
    contract, ids = build_public_contract(internal, pinned)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(contract), encoding="utf-8", newline="\n")
    ids_path.write_text(render_ids(ids), encoding="utf-8", newline="\n")
    print(f"Wrote {args.output} and {ids_path} ({len(ids)} public operations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
