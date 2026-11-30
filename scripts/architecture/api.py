"""Static guardrails for the service-free OpenAPI snapshot.

The admin UI checks its wrappers against the committed snapshot; this check
proves the snapshot itself still matches the routers declared in
:mod:`mcp_gateway.composition`. It never starts the application or connects to
a service.
"""

from __future__ import annotations

from pathlib import Path

from scripts import export_openapi as exporter

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]


def _repo_root(root: Path | None) -> Path:
    root = root or _DEFAULT_ROOT
    if root.name == "mcp_gateway" and root.parent.name == "src":
        return root.parent.parent
    return root


def check_api(root: Path | None = None) -> list[str]:
    """Report drift in the committed OpenAPI and generated operation files."""
    violations: list[str] = []
    repo = _repo_root(root)
    openapi_path = repo / "web" / "src" / "api" / "openapi.json"
    operations_path = exporter.operations_output(openapi_path)

    with exporter._temporary_bootstrap():
        schema = exporter.build_schema()
    expected_openapi = exporter.render(schema)
    expected_operations = exporter.render_operations(exporter.build_operations(schema))

    for path, expected in (
        (openapi_path, expected_openapi),
        (operations_path, expected_operations),
    ):
        if not path.exists():
            violations.append(f"API snapshot missing: {path.relative_to(repo)}")
            continue
        if path.read_text(encoding="utf-8") != expected:
            violations.append(
                f"API snapshot is stale: {path.relative_to(repo)} "
                "(regenerate with uv run python scripts/export_openapi.py)"
            )

    descriptor = exporter.build_operations(schema)["operations"]
    if not isinstance(descriptor, list):
        violations.append("generated operation descriptor has no operations list")
    else:
        ids = [operation["id"] for operation in descriptor]
        duplicates = sorted({operation_id for operation_id in ids if ids.count(operation_id) > 1})
        if duplicates:
            violations.append(f"duplicate OpenAPI operation ids: {', '.join(duplicates)}")
    return violations
