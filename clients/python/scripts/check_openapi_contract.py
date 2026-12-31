"""Cross-check the operation registry against the committed public contract.

Reads ``contracts/openapi-v1.json`` (the versioned public contract exported by
``scripts/export_public_api.py` in the mcp-gateway repo; ``ROOT`` is
``parents[3]``, the same anchor as ``generate_models.py``) and verifies:

- every registered ``(method, path)`` exists in the contract and every contract
  operation is registered (exact coverage: this client speaks the whole public
  surface);
- the registry id equals the contract's pinned ``operationId``;
- every path parameter is declared on the operation and in the contract;
- every request/response model the registry references is a generated wire
  model matching the contract schema (component name, or the operation-derived
  inline name), and the generated model's required fields are a subset of the
  contract schema's required fields;
- the contract is bearer-only and versioned, and contains none of the excluded
  families (data plane, OAuth facade, approvals, skill-catalog tokens, token
  management, settings/secrets, credential rotation);
- method/scope consistency: safe methods are read-scoped, unsafe methods are
  write-scoped unless the operation records an explicit read-only reason.

Generic report/schema-index/path-parameter/request-response/model-check
building blocks and ``ContractReport`` come from the exact-pinned
``quoin_devtools.client`` package; this script keeps the gateway client's
registry, allowlist/exclusion policy, naming policy and operator report.

Exit code 0 when there are no failures, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from quoin_devtools.client import (
    ContractReport,
    check_generated_model,
    check_operation_path_parameters,
    normalize_schema_name,
    request_schema,
    schema_index,
    success_schema,
)

from mcp_gateway_client.models import _generated
from mcp_gateway_client.operations import default_registry
from mcp_gateway_client.registry import (
    SAFE_METHODS,
    Operation,
    OperationRegistry,
    Scope,
)
from mcp_gateway_client.resources import typed_operation_ids

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"
API_PREFIX = "/api/v1"
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})

#: Families the public contract must never contain (hub ADR 0022).
EXCLUDED_FRAGMENTS: tuple[str, ...] = (
    "/mcp/",
    "/oauth/",
    "/approvals",
    "/.well-known/skills",
    "/auth/login",
    "/auth/logout",
    "/auth/tokens",
    "/admin/bootstrap",
    "/admin/config",
    "/admin/settings",
    "/admin/users",
    "/admin/mcp-catalog",
    "/admin/mcps/catalog",
    "/admin/audit/query",
    "/rotate-key",
    "/rotate-token",
    "/rotate-credential",
)


def check_contract(registry: OperationRegistry, snapshot: Mapping[str, Any]) -> ContractReport:
    """Run every contract check for ``registry`` against ``snapshot``."""
    report = ContractReport(registered=len(registry), typed=typed_operation_ids())
    paths = snapshot.get("paths") or {}
    schemas = (snapshot.get("components") or {}).get("schemas") or {}
    schema_index_map = schema_index(schemas)
    registered_routes: set[tuple[str, str]] = set()

    _check_security(snapshot, report)
    for path in paths:
        if not path.startswith(API_PREFIX + "/"):
            report.failures.append(f"{path}: contract path is not under {API_PREFIX}")
        for fragment in EXCLUDED_FRAGMENTS:
            if fragment in path:
                report.failures.append(
                    f"{path}: excluded family {fragment!r} in the public contract"
                )

    for operation in registry:
        key = f"{API_PREFIX}{operation.path}"
        method = operation.method.lower()
        registered_routes.add((method, key))
        document = (paths.get(key) or {}).get(method)
        if document is None:
            report.failures.append(
                f"{operation.id}: {operation.method} {key} is missing from "
                "contracts/openapi-v1.json"
            )
            continue
        if document.get("operationId") != operation.id:
            report.failures.append(
                f"{operation.id}: contract operationId is {document.get('operationId')!r}"
            )
        _check_scope(operation, report)
        check_operation_path_parameters(
            report,
            operation_id=operation.id,
            path=key,
            operation_params=operation.path_params,
            document=document,
            snapshot=snapshot,
        )
        _check_request(operation, document, schema_index_map, report)
        _check_response(operation, document, schema_index_map, report)

    for path in sorted(paths):
        for method in sorted(m for m in paths[path] if m.lower() in HTTP_METHODS):
            if (method.lower(), path) not in registered_routes:
                report.failures.append(
                    f"{method.upper()} {path} is in the contract but not registered"
                )
    return report


def _check_security(snapshot: Mapping[str, Any], report: ContractReport) -> None:
    schemes = (snapshot.get("components") or {}).get("securitySchemes") or {}
    if set(schemes) != {"bearerAuth"}:
        report.failures.append(
            f"contract security schemes are {sorted(schemes)}, expected bearerAuth"
        )
    for path, item in (snapshot.get("paths") or {}).items():
        for method, document in item.items():
            if method.lower() not in HTTP_METHODS:
                continue
            if document.get("security") != [{"bearerAuth": []}]:
                report.failures.append(f"{method.upper()} {path}: operation is not bearerAuth-only")


def _check_scope(operation: Operation, report: ContractReport) -> None:
    if operation.method in SAFE_METHODS:
        if operation.required_scope is not Scope.READ:
            report.failures.append(f"{operation.id}: safe method is not read-scoped")
        return
    if operation.required_scope is Scope.READ and not operation.scope_reason.strip():
        report.failures.append(
            f"{operation.id}: read scope on {operation.method} without a scope_reason"
        )
    if operation.required_scope is Scope.WRITE and operation.method == "GET":
        report.failures.append(f"{operation.id}: write scope on GET")


def _check_request(
    operation: Operation,
    document: Mapping[str, Any],
    schema_index_map: Mapping[str, Mapping[str, Any]],
    report: ContractReport,
) -> None:
    body = document.get("requestBody")
    if body is None:
        if operation.request_model is not None:
            report.failures.append(
                f"{operation.id}: registry declares a request model"
                " but the contract has no request body"
            )
        return
    if operation.request_model is None:
        report.failures.append(f"{operation.id}: contract has a request body but no request model")
        return
    content = body.get("content", {}) if isinstance(body, Mapping) else {}
    media_type = next(iter(content), "application/json")
    schema = request_schema(document, media_type) or {}
    expected = _expected_model_name(operation.id, schema, "Request")
    _check_model(
        operation.id,
        "request",
        operation.request_model,
        expected,
        schema,
        schema_index_map,
        report,
    )


def _check_response(
    operation: Operation,
    document: Mapping[str, Any],
    schema_index_map: Mapping[str, Mapping[str, Any]],
    report: ContractReport,
) -> None:
    success = next(
        (
            (code, response)
            for code, response in document.get("responses", {}).items()
            if code.startswith("2")
        ),
        None,
    )
    if success is None:
        report.failures.append(f"{operation.id}: contract declares no 2xx response")
        return
    code, response = success
    content = (response or {}).get("content") or {}
    if not content:
        if operation.response_model is not None:
            report.failures.append(
                f"{operation.id}: registry declares a response model but {code} has no body"
            )
        return
    media_type = next(iter(content), "application/json")
    schema = success_schema(document, media_type) or {}
    if _is_free_form_object(schema):
        if operation.response_model is not None:
            report.warnings.append(
                f"{operation.id}: free-form object response is wrapped in a generated model"
            )
        return
    if operation.response_model is None:
        report.failures.append(f"{operation.id}: contract has a {code} body but no response model")
        return
    expected = _expected_model_name(operation.id, schema, "Response")
    _check_model(
        operation.id,
        "response",
        operation.response_model,
        expected,
        schema,
        schema_index_map,
        report,
    )


def _expected_model_name(operation_id: str, schema: Mapping[str, Any], suffix: str) -> str:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return ref.rsplit("/", 1)[-1]
    return operation_id[0].upper() + operation_id[1:] + suffix


def _resolve_schema(
    schema: Mapping[str, Any], schema_index_map: Mapping[str, Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return schema_index_map.get(normalize_schema_name(ref.rsplit("/", 1)[-1]))
    return schema


def _check_model(
    operation_id: str,
    role: str,
    model: type,
    expected: str,
    schema: Mapping[str, Any],
    schema_index_map: Mapping[str, Mapping[str, Any]],
    report: ContractReport,
) -> None:
    name = model.__name__
    if name != expected:
        report.failures.append(
            f"{operation_id}: {role} model is {name}, contract implies {expected}"
        )
    if _resolve_schema(schema, schema_index_map) is None:
        report.failures.append(
            f"{operation_id}: {role} model {name} has no schema in contracts/openapi-v1.json"
        )
        return
    check_generated_model(
        report,
        operation_id=operation_id,
        role=role,
        model=model,
        schema=schema,
        schema_index_map=schema_index_map,
        generated_module=_generated,
    )


def _is_free_form_object(schema: Mapping[str, Any]) -> bool:
    return (
        schema.get("type") == "object"
        and schema.get("additionalProperties") is True
        and not schema.get("properties")
    )


def format_report(report: ContractReport, registry: OperationRegistry) -> str:
    """Render the report as the operator-facing coverage summary."""
    ids = {operation.id for operation in registry}
    execute_only = sorted(ids - report.typed)
    lines = ["mcp-gateway-client public OpenAPI contract check"]
    lines.append(
        f"registered operations: {report.registered}"
        f" (typed resource methods: {len(report.typed)};"
        f" execute()-only: {', '.join(execute_only) or 'none'})"
    )
    lines.extend(f"warning: {warning}" for warning in report.warnings)
    lines.extend(f"failure: {failure}" for failure in report.failures)
    lines.append(f"{len(report.failures)} failure(s), {len(report.warnings)} warning(s)")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--openapi",
        type=Path,
        default=OPENAPI_PATH,
        help="public OpenAPI contract to check (default: contracts/openapi-v1.json)",
    )
    args = parser.parse_args(argv)
    snapshot = json.loads(args.openapi.read_text(encoding="utf-8"))
    registry = default_registry()
    registry.validate()
    report = check_contract(registry, snapshot)
    print(format_report(report, registry))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
