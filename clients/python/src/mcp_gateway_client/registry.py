"""Declarative operation registry: metadata, lookup and validation.

An :class:`Operation` describes one public mcp-gateway endpoint as data:
method, path relative to ``/api/v1``, resource, required token scope, wire
models and the capabilities (retry safety, timeout) the executor reads. Nothing
in the client branches on an operation id; behaviour comes from this metadata.

:meth:`OperationRegistry.validate` is the single place that rejects an
incoherent table: duplicate ids or routes, path placeholders that disagree with
``path_params``, a scope that does not match the method's safety (unless a
read-only POST override carries a reason), an unknown API version and a
retry-safe write without a documented reason.

``python -m mcp_gateway_client.registry --check`` prints the default table and
validates it.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from .errors import ConfigurationError

if TYPE_CHECKING:
    from pydantic import BaseModel

__all__ = [
    "API_VERSIONS",
    "SAFE_METHODS",
    "Operation",
    "OperationRegistry",
    "Scope",
    "path_placeholders",
]

#: API path majors this client knows how to speak.
API_VERSIONS: frozenset[str] = frozenset({"v1"})

#: Methods that are safe to repeat without any extra contract.
SAFE_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

_PLACEHOLDER_RE = re.compile(r"\{([^{}]+)\}")


class Scope(StrEnum):
    """The token scope an operation needs."""

    READ = "read"
    WRITE = "write"


def path_placeholders(path: str) -> tuple[str, ...]:
    """The ``{placeholder}`` names in ``path``, in order of appearance."""
    return tuple(_PLACEHOLDER_RE.findall(path))


@dataclass(frozen=True, slots=True)
class Operation:
    """One public mcp-gateway endpoint as declarative metadata."""

    id: str
    method: str
    path: str
    resource: str
    required_scope: Scope
    request_model: type[BaseModel] | None
    response_model: type[BaseModel] | None
    retry_safe: bool = False
    retry_reason: str = ""
    timeout_seconds: float | None = None
    api_version: str = "v1"
    deprecated: bool = False
    summary: str = ""
    path_params: tuple[str, ...] = ()
    scope_reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "method", self.method.upper())
        object.__setattr__(self, "path_params", tuple(self.path_params))


class OperationRegistry:
    """An ordered collection of operations with lookup and validation."""

    def __init__(self, operations: Iterable[Operation] = ()) -> None:
        self._operations: list[Operation] = list(operations)

    def register(self, operation: Operation) -> None:
        """Append one operation (validation is a separate, explicit step)."""
        self._operations.append(operation)

    def extend(self, operations: Iterable[Operation]) -> OperationRegistry:
        """Return a new registry with ``operations`` appended."""
        return OperationRegistry((*self._operations, *operations))

    def get(self, operation_id: str) -> Operation:
        """Return the operation with ``operation_id`` or raise ``KeyError``."""
        for operation in self._operations:
            if operation.id == operation_id:
                return operation
        raise KeyError(f"unknown operation id: {operation_id!r}")

    def for_resource(self, resource: str) -> tuple[Operation, ...]:
        """Every operation belonging to ``resource``, in registration order."""
        return tuple(op for op in self._operations if op.resource == resource)

    def ids(self) -> tuple[str, ...]:
        """Every registered operation id, in registration order."""
        return tuple(op.id for op in self._operations)

    def validate(self) -> None:
        """Raise :class:`ConfigurationError` if the table is incoherent."""
        problems: list[str] = []
        seen_ids: set[str] = set()
        seen_routes: set[tuple[str, str]] = set()
        for operation in self._operations:
            label = operation.id or "<empty id>"
            if not operation.id:
                problems.append("operation with an empty id")
            if operation.id in seen_ids:
                problems.append(f"duplicate operation id {operation.id!r}")
            seen_ids.add(operation.id)

            route = (operation.method, operation.path)
            if route in seen_routes:
                problems.append(f"duplicate route {operation.method} {operation.path}")
            seen_routes.add(route)

            if not operation.path.startswith("/"):
                problems.append(f"{label}: path must start with '/', got {operation.path!r}")
            if operation.path.startswith("/api/"):
                problems.append(
                    f"{label}: path must be relative to /api/v1, not include the API prefix"
                )
            placeholders = path_placeholders(operation.path)
            declared = tuple(operation.path_params)
            if len(set(declared)) != len(declared):
                problems.append(f"{label}: path_params contains duplicates")
            for name in placeholders:
                if name not in declared:
                    problems.append(
                        f"{label}: path placeholder {{{name}}} is not declared in path_params"
                    )
            for name in declared:
                if name not in placeholders:
                    problems.append(f"{label}: path parameter {name!r} does not appear in the path")

            if operation.method not in SAFE_METHODS and operation.method not in {
                "POST",
                "PUT",
                "PATCH",
                "DELETE",
            }:
                problems.append(f"{label}: unsupported HTTP method {operation.method!r}")
            if operation.required_scope is Scope.WRITE and operation.method in SAFE_METHODS:
                problems.append(f"{label}: write scope on safe method {operation.method}")
            if operation.required_scope is Scope.READ and operation.method not in SAFE_METHODS:
                if not operation.scope_reason.strip():
                    problems.append(
                        f"{label}: read scope on unsafe method {operation.method}"
                        " needs an explicit scope_reason"
                    )

            if operation.api_version not in API_VERSIONS:
                problems.append(f"{label}: unknown api_version {operation.api_version!r}")

            if (
                operation.retry_safe
                and operation.method not in SAFE_METHODS
                and not operation.retry_reason.strip()
            ):
                problems.append(
                    f"{label}: retry_safe write {operation.method} needs a retry_reason"
                )

        if problems:
            raise ConfigurationError("invalid operation registry: " + "; ".join(problems))

    def __iter__(self) -> Iterator[Operation]:
        return iter(self._operations)

    def __len__(self) -> int:
        return len(self._operations)


def _print_table(registry: OperationRegistry) -> None:
    columns = (
        ("operation", lambda op: op.id),
        ("method", lambda op: op.method),
        ("path", lambda op: op.path),
        ("scope", lambda op: op.required_scope.value),
        ("retry", lambda op: op.retry_reason or ("safe" if op.retry_safe else "-")),
        ("deprecated", lambda op: "yes" if op.deprecated else "no"),
    )
    rows = [tuple(render(op) for _, render in columns) for op in registry]
    widths = [
        max(len(header), *(len(row[index]) for row in rows)) if rows else len(header)
        for index, (header, _) in enumerate(columns)
    ]
    print("  ".join(header.ljust(widths[i]) for i, (header, _) in enumerate(columns)))
    for row in rows:
        print("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)))


def main(argv: Sequence[str] | None = None) -> int:
    """Print the default operation table; with ``--check`` also validate it."""
    parser = argparse.ArgumentParser(
        prog="python -m mcp_gateway_client.registry",
        description="Print the mcp-gateway-client operation registry.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate the registry after printing it (exit 1 when invalid)",
    )
    args = parser.parse_args(argv)

    from .operations import default_registry

    registry = default_registry()
    _print_table(registry)
    if args.check:
        try:
            registry.validate()
        except ConfigurationError as exc:
            print(f"registry check failed: {exc}", file=sys.stderr)
            return 1
        print(f"registry OK: {len(registry)} operations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
