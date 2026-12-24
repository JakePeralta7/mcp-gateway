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

Exit code 0 when there are no failures, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from mcp_gateway_client.models import _generated
from mcp_gateway_client.operations import default_registry
from mcp_gateway_client.registry import (
    SAFE_METHODS,
    Operation,
    OperationRegistry,
    Scope,
    path_placeholders,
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


@dataclass(slots=True)
class ContractReport:
    """Failures block a release; warnings are the incremental-growth list."""

    registered: int = 0
    typed: frozenset[str] = frozenset()
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


def check_contract(registry: OperationRegistry, snapshot: Mapping[str, Any]) -> ContractReport:
    """Run every contract check for ``registry`` against ``snapshot``."""
    report = ContractReport(registered=len(registry), typed=typed_operation_ids())
    paths = snapshot.get("paths") or {}
    schemas = (snapshot.get("components") or {}).get("schemas") or {}
    schema_index = _schema_index(schemas)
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
        _check_path_parameters(operation, key, document, snapshot, report)
        _check_request(operation, document, schema_index, report)
        _check_response(operation, document, schema_index, report)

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


def _check_path_parameters(
    operation: Operation,
    key: str,
    document: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    report: ContractReport,
) -> None:
    placeholders = path_placeholders(key)
    declared_in_snapshot = _declared_path_parameters(document, snapshot)
    for name in placeholders:
        if name not in operation.path_params:
            report.failures.append(
                f"{operation.id}: contract path parameter {name!r} is not declared on the operation"
            )
        if name not in declared_in_snapshot:
            report.failures.append(
                f"{operation.id}: path parameter {name!r} is not declared in the contract operation"
            )
    for name in operation.path_params:
        if name not in placeholders:
            report.failures.append(
                f"{operation.id}: operation path parameter {name!r} does not appear in {key}"
            )


def _check_request(
    operation: Operation,
    document: Mapping[str, Any],
    schema_index: Mapping[str, Mapping[str, Any]],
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
    schema = next(iter(body.get("content", {}).values()), {}).get("schema", {})
    expected = _expected_model_name(operation.id, schema, "Request")
    _check_model(
        operation.id,
        "request",
        operation.request_model,
        expected,
        _resolve_schema(schema, schema_index),
        report,
    )


def _check_response(
    operation: Operation,
    document: Mapping[str, Any],
    schema_index: Mapping[str, Mapping[str, Any]],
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
    schema = next(iter(content.values())).get("schema", {})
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
        _resolve_schema(schema, schema_index),
        report,
    )


def _expected_model_name(operation_id: str, schema: Mapping[str, Any], suffix: str) -> str:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return ref.rsplit("/", 1)[-1]
    return operation_id[0].upper() + operation_id[1:] + suffix


def _resolve_schema(
    schema: Mapping[str, Any], schema_index: Mapping[str, Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return schema_index.get(_normalize(ref.rsplit("/", 1)[-1]))
    return schema


def _check_model(
    operation_id: str,
    role: str,
    model: type,
    expected: str,
    schema: Mapping[str, Any] | None,
    report: ContractReport,
) -> None:
    name = model.__name__
    if name != expected:
        report.failures.append(
            f"{operation_id}: {role} model is {name}, contract implies {expected}"
        )
    if getattr(_generated, name, None) is not model:
        report.failures.append(f"{operation_id}: {role} model {name} is not a generated wire model")
        return
    if schema is None:
        report.failures.append(
            f"{operation_id}: {role} model {name} has no schema in contracts/openapi-v1.json"
        )
        return
    _check_root_items(operation_id, role, model, schema, report)
    if _is_root_model(model):
        return
    generated_required = {
        field_name for field_name, info in model.model_fields.items() if info.is_required()
    }
    contract_required = set(schema.get("required") or ())
    extra = sorted(generated_required - contract_required)
    if extra:
        report.failures.append(
            f"{operation_id}: {role} model {name} requires {extra} but the contract schema does not"
        )


def _check_root_items(
    operation_id: str,
    role: str,
    model: type,
    schema: Mapping[str, Any],
    report: ContractReport,
) -> None:
    if not _is_root_model(model):
        return
    root_field = model.model_fields.get("root")
    if root_field is None:
        return
    args = get_args(root_field.annotation)
    items = schema.get("items") if isinstance(schema, Mapping) else None
    if not args or not isinstance(items, Mapping):
        return
    ref = items.get("$ref")
    if not isinstance(ref, str):
        return
    expected_item = ref.rsplit("/", 1)[-1]
    actual = args[0]
    if getattr(actual, "__name__", None) != expected_item:
        report.failures.append(
            f"{operation_id}: {role} model {model.__name__} wraps {actual!r},"
            f" contract items are {expected_item}"
        )


def _is_root_model(model: type) -> bool:
    from pydantic import RootModel

    return issubclass(model, RootModel)


def _is_free_form_object(schema: Mapping[str, Any]) -> bool:
    return (
        schema.get("type") == "object"
        and schema.get("additionalProperties") is True
        and not schema.get("properties")
    )


def _declared_path_parameters(document: Mapping[str, Any], snapshot: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()
    for parameter in document.get("parameters") or ():
        resolved = _resolve_ref(parameter, snapshot)
        if resolved.get("in") == "path" and resolved.get("name"):
            names.add(resolved["name"])
    return names


def _resolve_ref(value: Any, snapshot: Mapping[str, Any]) -> Any:
    ref = value.get("$ref") if isinstance(value, Mapping) else None
    if not ref:
        return value
    target: Any = snapshot
    for part in ref.lstrip("#/").split("/"):
        target = target[part]
    return target


def _normalize(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", name)


def _schema_index(schemas: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    index: dict[str, Mapping[str, Any]] = {}
    for name, schema in schemas.items():
        if isinstance(schema, Mapping):
            index.setdefault(_normalize(name), schema)
    return index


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
