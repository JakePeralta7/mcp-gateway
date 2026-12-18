"""Boundary checks for the neutral gateway environment scrubber.

``scrub_gateway_env`` is a pure process-environment utility: it must live in
the neutral top-level `mcp_gateway.env_scrub` module, not inside the MCP
container package, and `mcp_gateway.mcps.env_scrub` may only re-export it for
one release.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

from mcp_gateway import env_scrub
from mcp_gateway.mcps.env_scrub import scrub_gateway_env as shim_scrub

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"


def _module_name(path: Path) -> str:
    relative = path.relative_to(SOURCE_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(("mcp_gateway", *parts))


def _resolved_imports(path: Path) -> set[str]:
    """Resolve every import in `path` to an absolute module name."""
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                base = package
                for _ in range(node.level - 1):
                    base = base.rpartition(".")[0]
                if node.module:
                    base = f"{base}.{node.module}" if base else node.module
            resolved.add(base)
    return resolved


def test_env_scrub_module_is_neutral() -> None:
    imports = _resolved_imports(SOURCE_ROOT / "env_scrub.py")

    offenders = {
        name for name in imports if name == "mcp_gateway" or name.startswith("mcp_gateway.")
    }
    assert offenders == set()


def test_mcps_env_scrub_is_a_reexport_shim() -> None:
    path = SOURCE_ROOT / "mcps" / "env_scrub.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    assert not any(
        isinstance(node, ast.FunctionDef) and node.name == "scrub_gateway_env"
        for node in ast.walk(tree)
    )
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = {target.id for target in node.targets if isinstance(target, ast.Name)}
            assert not targets & {"_GATEWAY_ENV_DROP_EXACT", "_GATEWAY_ENV_DROP_PREFIX"}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assert node.target.id not in {"_GATEWAY_ENV_DROP_EXACT", "_GATEWAY_ENV_DROP_PREFIX"}

    from_nodes = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert from_nodes
    assert {node.module for node in from_nodes} == {"mcp_gateway.env_scrub"}

    from mcp_gateway import env_scrub

    assert shim_scrub is env_scrub.scrub_gateway_env


def test_no_src_module_imports_the_mcps_shim() -> None:
    target = "mcp_gateway.mcps.env_scrub"
    offenders: dict[str, set[str]] = {}
    for path in SOURCE_ROOT.rglob("*.py"):
        imports = _resolved_imports(path)
        if target in imports:
            offenders.setdefault(str(path.relative_to(SOURCE_ROOT)), set()).add(target)
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "mcp_gateway.mcps"
                and any(alias.name == "env_scrub" for alias in node.names)
            ):
                offenders.setdefault(str(path.relative_to(SOURCE_ROOT)), set()).add(target)

    assert offenders == {}


def _set_controlled_env(monkeypatch, tmp_path: Path) -> tuple[str, str]:
    venv_entry = str(tmp_path / ".venv" / "bin")
    normal_entry = str(tmp_path / "bin")
    monkeypatch.setenv("PATH", os.pathsep.join([venv_entry, normal_entry]))
    for key in (
        "MCP_GATEWAY_DATABASE_URL",
        "MCP_GATEWAY_MASTER_KEY",
        "MCP_GATEWAY_NEW_MASTER_KEY",
        "GATEWAY_PROBE",
        "MCP_GATEWAY_INTERNAL_PROBE",
        "UV_PROBE",
        "VIRTUAL_ENV",
        "PYTHONHOME",
        "PYTHONPATH",
    ):
        monkeypatch.setenv(key, "leak-me")
    monkeypatch.setenv("MCP_GATEWAY_REPLICA_ID", "replica-1")
    return venv_entry, normal_entry


def test_scrub_drops_gateway_secrets_and_venv_path(monkeypatch, tmp_path: Path) -> None:
    venv_entry, normal_entry = _set_controlled_env(monkeypatch, tmp_path)

    cleaned = env_scrub.scrub_gateway_env()

    for key in (
        "MCP_GATEWAY_DATABASE_URL",
        "MCP_GATEWAY_MASTER_KEY",
        "MCP_GATEWAY_NEW_MASTER_KEY",
        "GATEWAY_PROBE",
        "MCP_GATEWAY_INTERNAL_PROBE",
        "UV_PROBE",
        "VIRTUAL_ENV",
        "PYTHONHOME",
        "PYTHONPATH",
    ):
        assert key not in cleaned
    assert cleaned["MCP_GATEWAY_REPLICA_ID"] == "replica-1"
    path_entries = cleaned["PATH"].split(os.pathsep)
    assert venv_entry not in path_entries
    assert normal_entry in path_entries


def test_scrub_returns_a_copy(monkeypatch) -> None:
    monkeypatch.setenv("SCRUB_COPY_PROBE", "present")

    cleaned = env_scrub.scrub_gateway_env()

    assert cleaned is not os.environ
    del cleaned["SCRUB_COPY_PROBE"]
    assert os.environ["SCRUB_COPY_PROBE"] == "present"


def test_shim_and_neutral_module_are_behaviorally_identical(monkeypatch, tmp_path: Path) -> None:
    _set_controlled_env(monkeypatch, tmp_path)

    assert shim_scrub() == env_scrub.scrub_gateway_env()
