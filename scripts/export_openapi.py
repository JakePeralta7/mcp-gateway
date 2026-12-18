"""Export the service-free API surface consumed by the admin UI.

The snapshot intentionally includes the routers registered by
``composition.py`` but not the frontend catch-all or the environment-dependent
OAuth facade routes added by ``main.py``. It is generated without Postgres,
ClickHouse, Docker, or ``create_app()`` so it can gate merges in CI.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "web" / "src" / "api" / "openapi.json"
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


@contextlib.contextmanager
def _temporary_bootstrap() -> Iterator[None]:
    """Provide dummy bootstrap env required at config import time."""
    missing: list[str] = []
    if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
        os.environ["MCP_GATEWAY_DATABASE_URL"] = (
            "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
        )
        missing.append("MCP_GATEWAY_DATABASE_URL")
    if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
        os.environ["MCP_GATEWAY_MASTER_KEY"] = base64.b64encode(b"0" * 32).decode("ascii")
        missing.append("MCP_GATEWAY_MASTER_KEY")
    try:
        yield
    finally:
        for name in missing:
            os.environ.pop(name, None)


def build_schema() -> dict[str, object]:
    from fastapi import FastAPI

    from mcp_gateway.composition import FRONTEND_LAST, features, resolve_router
    from mcp_gateway.error_handlers import error_responses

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
    return app.openapi()


def render(schema: dict[str, object]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def operations_output(openapi_output: Path) -> Path:
    return openapi_output.parent / "generated" / "operations.json"


def build_operations(schema: dict[str, object]) -> dict[str, object]:
    """Flatten the schema into the stable operation descriptors the UI checks."""
    paths = schema.get("paths", {})
    if not isinstance(paths, dict):
        raise ValueError("OpenAPI schema has no paths object")
    operations: list[dict[str, str]] = []
    for path, methods in sorted(paths.items()):
        if not isinstance(methods, dict):
            continue
        for method in HTTP_METHODS:
            operation = methods.get(method)
            if not isinstance(operation, dict):
                continue
            operation_id = operation.get("operationId")
            if not isinstance(operation_id, str) or not operation_id:
                raise ValueError(f"{method.upper()} {path} has no operationId")
            tags = operation.get("tags")
            tag = tags[0] if isinstance(tags, list) and tags else ""
            operations.append(
                {"id": operation_id, "method": method.upper(), "path": path, "tag": tag}
            )
    return {"operations": operations}


def render_operations(descriptor: dict[str, object]) -> str:
    return json.dumps(descriptor, indent=2, sort_keys=True) + "\n"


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
        with _temporary_bootstrap():
            schema = build_schema()
    expected_openapi = render(schema)
    expected_operations = render_operations(build_operations(schema))
    drift: list[str] = []
    for path, expected in (
        (output, expected_openapi),
        (operations_output(output), expected_operations),
    ):
        if not path.exists():
            drift.append(f"API snapshot missing: {_display_path(path)}")
        elif path.read_text(encoding="utf-8") != expected:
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

    with _temporary_bootstrap():
        schema = build_schema()
    expected_openapi = render(schema)
    expected_operations = render_operations(build_operations(schema))
    operations_path = operations_output(args.output)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    operations_path.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(expected_openapi, encoding="utf-8", newline="\n")
    operations_path.write_text(expected_operations, encoding="utf-8", newline="\n")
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
