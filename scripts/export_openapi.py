"""Export the service-free API surface consumed by the admin UI.

The snapshot intentionally includes the routers registered by
``composition.py`` but not the frontend catch-all or the environment-dependent
OAuth facade routes added by ``main.py``. It is generated without Postgres,
ClickHouse, Docker, or ``create_app()`` so it can gate merges in CI.

Deterministic rendering, freshness comparison, operation iteration and file
writing come from the exact-pinned ``quoin_devtools.openapi`` package. This
script keeps the gateway's service-free router composition, bootstrap helper,
security policy and snapshot layout (OpenAPI, operation descriptors, pinned
operation IDs and token-scope registry).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

from quoin_devtools.openapi import (
    check_rendered,
    render_json,
    write_rendered,
)
from quoin_devtools.openapi import iter_operations as _shared_iter_operations

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.bootstrap_env import temporary_bootstrap  # noqa: E402

DEFAULT_OUTPUT = ROOT / "web" / "src" / "api" / "openapi.json"
render = render_json

#: The gateway exporter intentionally supports these seven methods (no TRACE)
#: in the committed path/method order used by operations.json.
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
_METHOD_ORDER = {method: index for index, method in enumerate(HTTP_METHODS)}


def iter_operations(
    schema: dict[str, object],
) -> Iterator[tuple[str, str, Mapping[str, object]]]:
    """Shared iteration filtered to the gateway's seven-method policy."""
    supported = [
        (path, method, operation)
        for path, method, operation in _shared_iter_operations(schema)
        if method in _METHOD_ORDER
    ]
    yield from sorted(supported, key=lambda item: (item[0], _METHOD_ORDER[item[1]]))


def build_schema() -> dict[str, object]:
    from fastapi import FastAPI

    from app.composition import FRONTEND_LAST, features, resolve_router
    from app.error_handlers import error_responses

    app = FastAPI(title="mcp-gateway API surface", version="1.0.0")
    seen: set[int] = set()
    for feature in features():
        if feature.sentinel == FRONTEND_LAST:
            continue
        router = resolve_router(feature)
        if id(router) in seen:
            continue
        seen.add(id(router))
        app.include_router(router, responses=error_responses())
    return apply_security(app.openapi())


#: Operations that need no gateway credential (session or bearer).
_PUBLIC_PATHS = frozenset(
    {
        "/healthz",
        "/readyz",
        "/api/auth/login",
        "/api/admin/bootstrap",
        "/api/auth/oidc/authorize",
        "/api/auth/oidc/callback",
        "/api/auth/oidc/config",
    }
)
#: HITL approval decisions authenticate by a one-time HMAC query token.
_APPROVAL_PREFIX = "/api/approvals/"


def _security_schemes() -> dict[str, dict[str, object]]:
    """Auth schemes for the UI snapshot.

    The session cookie name is configurable at runtime; the contract documents
    the Settings default rather than a second hardcoded copy of the literal.
    """
    from app.config import Settings

    cookie_name = Settings.model_fields["session_cookie_name"].default
    return {
        "bearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "mcpapi_ API token",
            "description": (
                "API token for the versioned public API (/api/v1). Tokens are "
                "issued in the mcp-gateway UI and are never accepted in a query "
                "string or cookie."
            ),
        },
        "sessionCookie": {
            "type": "apiKey",
            "in": "cookie",
            "name": cookie_name,
            "description": (
                "Admin UI session cookie (CSRF-protected, same-origin only); "
                "the cookie name is configurable and this documents the default."
            ),
        },
    }


def apply_security(schema: dict[str, object]) -> dict[str, object]:
    """Declare the auth schemes and attach security to authenticated operations.

    Cookie auth is documented separately from bearer auth so a generated
    client never treats the session cookie as the default credential. Bearer
    is listed only where API tokens are accepted at all; the always-forbidden
    families advertise the session cookie alone.
    """
    from app.auth.api_tokens import is_token_forbidden

    paths = schema.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("OpenAPI schema has no paths object")
    components = schema.setdefault("components", {})
    if not isinstance(components, dict):
        raise ValueError("OpenAPI components is not an object")
    components["securitySchemes"] = _security_schemes()
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        for method in HTTP_METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            if path in _PUBLIC_PATHS or path.startswith(_APPROVAL_PREFIX):
                continue
            security: list[dict[str, list[str]]] = []
            if not is_token_forbidden(method.upper(), path):
                security.append({"bearerAuth": []})
            security.append({"sessionCookie": []})
            operation["security"] = security
    return schema


def operation_ids_output(openapi_output: Path) -> Path:
    return openapi_output.parent / "operation-ids.json"


def scope_registry_output() -> Path:
    return ROOT / "app" / "auth" / "token_scope_registry.json"


def build_scope_registry(schema: dict[str, object]) -> dict[str, str]:
    """Every REST operation's read/write class, pinned in one committed file."""
    from app.auth.token_scopes import classify

    operations = build_operations(schema)["operations"]
    if not isinstance(operations, list):
        raise ValueError("operation descriptor is not a list")
    return {
        f"{operation['method']} {operation['path']}": classify(
            operation["method"], operation["path"]
        )
        for operation in operations
    }


def render_scope_registry(registry: dict[str, str]) -> str:
    return render_json({"operations": registry})


def build_operation_ids(schema: dict[str, object]) -> list[str]:
    """Sorted operation IDs pinned as the rename/removal ratchet."""
    operations = build_operations(schema)["operations"]
    if not isinstance(operations, list):
        raise ValueError("operation descriptor is not a list")
    return sorted(operation["id"] for operation in operations)


def render_operation_ids(ids: list[str]) -> str:
    return render_json(ids)


def operations_output(openapi_output: Path) -> Path:
    return openapi_output.parent / "generated" / "operations.json"


def build_operations(schema: dict[str, object]) -> dict[str, object]:
    """Flatten the schema into the stable operation descriptors the UI checks."""
    operations: list[dict[str, str]] = []
    for path, method, operation in iter_operations(schema):
        operation_id = operation.get("operationId")
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError(f"{method.upper()} {path} has no operationId")
        tags = operation.get("tags")
        tag = tags[0] if isinstance(tags, list) and tags else ""
        operations.append({"id": operation_id, "method": method.upper(), "path": path, "tag": tag})
    return {"operations": operations}


def render_operations(descriptor: dict[str, object]) -> str:
    return render_json(descriptor)


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def snapshot_drift(
    output: Path = DEFAULT_OUTPUT, schema: dict[str, object] | None = None
) -> list[str]:
    """Return every committed-snapshot drift message for ``output``.

    Builds the schema dynamically (so tests may monkeypatch
    :func:`build_schema`) unless the caller supplies one it already built.
    """
    if schema is None:
        with temporary_bootstrap():
            schema = build_schema()
    expected_openapi = render(schema)
    expected_operations = render_operations(build_operations(schema))
    expected_ids = render_operation_ids(build_operation_ids(schema))
    drift: list[str] = []
    for path, expected in (
        (output, expected_openapi),
        (operations_output(output), expected_operations),
        (operation_ids_output(output), expected_ids),
        (scope_registry_output(), render_scope_registry(build_scope_registry(schema))),
    ):
        if not path.exists():
            drift.append(f"API snapshot missing: {_display_path(path)}")
        elif not check_rendered(path, expected):
            drift.append(
                f"API snapshot is stale: {_display_path(path)} "
                "(regenerate with uv run python scripts/export_openapi.py)"
            )
    return drift


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if the committed snapshot is stale",
    )
    args = parser.parse_args()

    if args.check:
        drift = snapshot_drift(args.output)
        if drift:
            for message in drift:
                print(message)
            print("Regenerate with: uv run python scripts/export_openapi.py")
            return 1
        paths = build_path_count(args.output.read_text(encoding="utf-8"))
        operations_path = operations_output(args.output)
        operations = len(json.loads(operations_path.read_text(encoding="utf-8"))["operations"])
        print(f"API snapshots are current ({paths} paths, {operations} operations).")
        return 0

    with temporary_bootstrap():
        schema = build_schema()
    expected_openapi = render(schema)
    expected_operations = render_operations(build_operations(schema))
    expected_ids = render_operation_ids(build_operation_ids(schema))
    operations_path = operations_output(args.output)
    ids_path = operation_ids_output(args.output)

    write_rendered(args.output, expected_openapi)
    write_rendered(operations_path, expected_operations)
    write_rendered(ids_path, expected_ids)
    scope_path = scope_registry_output()
    write_rendered(scope_path, render_scope_registry(build_scope_registry(schema)))
    print(
        f"Wrote {args.output} and {operations_path} ({build_path_count(expected_openapi)} paths)."
    )
    return 0


def build_path_count(rendered: str) -> int:
    schema = json.loads(rendered)
    paths = schema.get("paths", {})
    return len(paths) if isinstance(paths, dict) else 0


if __name__ == "__main__":
    raise SystemExit(main())
