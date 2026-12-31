"""Export and check the versioned public API contract (hub ADR 0022).

The public contract is ``/api/v1``, built from the same service-free router
composition as the admin UI snapshot but restricted to the explicit allowlist
in :mod:`app.api.public_contract`. It declares ``bearerAuth`` as its
only security scheme, carries stable explicit operation IDs pinned in
``contracts/operation-ids.json``, and prunes component schemas to the ones the
allowlisted operations actually reference.

Deterministic rendering, freshness comparison, unreferenced-schema pruning,
operation-ID/security validation and file writing come from the exact-pinned
``quoin_devtools.openapi`` package. This script keeps the gateway's
allowlist, path remapping, bearer policy, contract metadata and fail-closed
unknown-schema check.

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

from quoin_devtools.openapi import (
    check_rendered,
    prune_unreferenced_schemas,
    render_json,
    validate_openapi,
    write_rendered,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_OUTPUT = ROOT / "contracts" / "openapi-v1.json"
_OPERATION_FIELDS = (
    "summary",
    "description",
    "tags",
    "parameters",
    "requestBody",
    "responses",
    "deprecated",
)
render = render_json


def ids_output(openapi_output: Path) -> Path:
    return openapi_output.parent / "operation-ids.json"


def _internal_operations(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from scripts import export_openapi as internal_exporter

    return {
        f"{method.upper()} {path}": operation
        for path, method, operation in internal_exporter.iter_operations(schema)
    }


def _unknown_schema_refs(document: Any, schemas: dict[str, Any]) -> list[str]:
    """Schema names referenced by ``document`` that are absent from ``schemas``."""
    missing: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.removeprefix("#/components/schemas/")
                if name not in schemas:
                    missing.add(name)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(document)
    return sorted(missing)


def build_public_contract(
    internal: dict[str, Any], pinned_ids: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the public schema plus the explicit operation-ID map."""
    from app.api.public_contract import (
        PUBLIC_API_PREFIX,
        PUBLIC_OPERATIONS,
        PUBLIC_SECURITY_SCHEME,
        derive_operation_id,
        public_path,
    )
    from app.auth.api_tokens import is_token_forbidden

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
    all_schemas = (internal.get("components") or {}).get("schemas") or {}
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
            "schemas": dict(all_schemas),
            "securitySchemes": {PUBLIC_SECURITY_SCHEME: bearer},
        },
    }
    expected_routes = {
        f"{method} {public_path(path)}": ids[f"{method} {path}"]
        for method, path in PUBLIC_OPERATIONS
    }
    problems = validate_openapi(
        contract,
        expected_operation_ids=expected_routes,
        expected_exhaustive=True,
        required_schemes=(PUBLIC_SECURITY_SCHEME,),
        allowed_schemes=(PUBLIC_SECURITY_SCHEME,),
        require_operation_security=True,
    )
    if problems:
        raise ValueError("invalid public contract: " + "; ".join(problems))
    prune_unreferenced_schemas(contract)
    unknown = _unknown_schema_refs(contract, contract["components"]["schemas"])
    if unknown:
        raise ValueError(f"public contract references unknown schema {unknown[0]!r}")
    return contract, dict(sorted(ids.items()))


def render_ids(ids: dict[str, str]) -> str:
    return render_json(ids)


def contract_drift(output: Path = DEFAULT_OUTPUT) -> list[str]:
    """Every public-contract or operation-ID ratchet drift message."""
    from scripts import export_openapi as internal_exporter
    from scripts.bootstrap_env import temporary_bootstrap

    with temporary_bootstrap():
        internal = internal_exporter.build_schema()
    ids_path = ids_output(output)
    pinned: dict[str, str] | None = None
    if ids_path.exists():
        pinned = json.loads(ids_path.read_text(encoding="utf-8"))
    contract, ids = build_public_contract(internal, pinned)
    drift: list[str] = []
    if not output.exists():
        drift.append(f"public API contract missing: {output}")
    elif not check_rendered(output, render(contract)):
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
    from scripts.bootstrap_env import temporary_bootstrap

    with temporary_bootstrap():
        internal = internal_exporter.build_schema()
    ids_path = ids_output(args.output)
    pinned: dict[str, str] | None = None
    if ids_path.exists():
        pinned = json.loads(ids_path.read_text(encoding="utf-8"))
    contract, ids = build_public_contract(internal, pinned)
    write_rendered(args.output, render(contract))
    write_rendered(ids_path, render_ids(ids))
    print(f"Wrote {args.output} and {ids_path} ({len(ids)} public operations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
