"""Packaging, docs and Dockerfile invariants (all checkable without Docker)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from gateway_admin_mcp import __version__
from gateway_admin_mcp.allowlist import TOOL_SPECS

PROJECT = Path(__file__).resolve().parents[1]
REPO = PROJECT.parents[1]


def pyproject() -> dict:
    return tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))


def test_project_metadata() -> None:
    project = pyproject()["project"]
    assert project["name"] == "mcp-gateway-admin-mcp"
    assert project["version"] == __version__ == "0.1.0"
    assert project["requires-python"] == ">=3.14"
    assert project["scripts"] == {"gateway-admin-mcp": "gateway_admin_mcp.server:main"}
    dependencies = project["dependencies"]
    assert "mcp-gateway-client==0.1.0" in dependencies
    assert any(dependency.startswith("mcp>=") for dependency in dependencies)
    assert any(dependency.startswith("pydantic>=") for dependency in dependencies)


def test_client_path_source_until_published() -> None:
    sources = pyproject()["tool"]["uv"]["sources"]
    assert sources["mcp-gateway-client"] == {"path": "../../clients/python"}
    assert (PROJECT / "uv.lock").is_file()


def test_wheel_ships_only_the_package() -> None:
    wheel = pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["packages"] == ["src/gateway_admin_mcp"]
    assert (PROJECT / "src" / "gateway_admin_mcp" / "py.typed").is_file()


def test_readme_tool_table_matches_the_allowlist() -> None:
    pattern = re.compile(
        r"^\| \`(?P<name>[a-z0-9_]+)\` \| \`(?P<op>[A-Za-z0-9]+)\` \| (?P<access>read|write)"
        r"(?P<destructive> \(destructive\))? \|$"
    )
    documented: dict[str, tuple[str, str, bool]] = {}
    for line in (PROJECT / "README.md").read_text(encoding="utf-8").splitlines():
        match = pattern.match(line)
        if match is None:
            continue
        documented[match.group("name")] = (
            match.group("op"),
            match.group("access"),
            match.group("destructive") is not None,
        )
    expected = {
        spec.name: (spec.operation_id, spec.access.value, spec.destructive) for spec in TOOL_SPECS
    }
    assert documented == expected
    assert len(documented) == 56


def test_env_vars_are_documented_everywhere() -> None:
    server_source = (PROJECT / "src" / "gateway_admin_mcp" / "server.py").read_text(
        encoding="utf-8"
    )
    names = set(re.findall(r'"(MCP_GATEWAY_[A-Z_]+)"', server_source))
    assert names
    env_example = (PROJECT / ".env.example").read_text(encoding="utf-8")
    readme = (PROJECT / "README.md").read_text(encoding="utf-8")
    for name in sorted(names):
        assert name in env_example, name
        assert name in readme, name


def test_source_never_imports_the_gateway_app_or_reads_its_secrets() -> None:
    forbidden = (
        re.compile(r"^\s*(?:from|import) mcp_gateway\b(?!_client)", re.MULTILINE),
        re.compile(r"^\s*(?:from|import) app\b", re.MULTILINE),
        re.compile(r"MCP_GATEWAY_DATABASE_URL"),
        re.compile(r"MCP_GATEWAY_MASTER_KEY"),
    )
    for path in (PROJECT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            assert not pattern.search(text), f"{path} matches {pattern.pattern}"


def test_stdio_only() -> None:
    server_source = (PROJECT / "src" / "gateway_admin_mcp" / "server.py").read_text(
        encoding="utf-8"
    )
    assert 'transport="stdio"' in server_source
    assert "streamable" not in server_source
    assert 'run(transport="http")' not in server_source


_PINNED_IMAGE = re.compile(
    r"(python:3\.15\.3-slim|ghcr\.io/astral-sh/uv:0\.13\.7)@sha256:([0-9a-f]{64})"
)


def _pinned_images(dockerfile: str) -> dict[str, str]:
    return dict(_PINNED_IMAGE.findall(dockerfile))


def test_dockerfile_is_digest_pinned_non_root_and_secret_free() -> None:
    dockerfile = (REPO / "docker" / "gateway-admin-mcp.Dockerfile").read_text(encoding="utf-8")
    from_lines = [line for line in dockerfile.splitlines() if line.startswith("FROM ")]
    assert len(from_lines) == 2
    for line in from_lines:
        assert "@sha256:" in line, line
        assert ":latest" not in line, line
    assert "ghcr.io/astral-sh/uv:0.13.7@sha256:" in dockerfile
    assert re.search(r"^USER app$", dockerfile, re.MULTILINE)
    assert not re.search(r"^USER root$", dockerfile, re.MULTILINE)
    assert "MCP_GATEWAY_API_TOKEN" not in dockerfile
    assert "MCP_GATEWAY_MASTER_KEY" not in dockerfile
    assert "ARG " not in dockerfile
    assert 'ENTRYPOINT ["python", "-m", "gateway_admin_mcp"]' in dockerfile
    assert "python:3.15.3-slim@sha256:" in dockerfile


def test_dockerfile_base_digests_match_the_gateway_image() -> None:
    mcp = _pinned_images(
        (REPO / "docker" / "gateway-admin-mcp.Dockerfile").read_text(encoding="utf-8")
    )
    gateway = _pinned_images((REPO / "docker" / "app.Dockerfile").read_text(encoding="utf-8"))
    assert set(mcp) == {"python:3.15.3-slim", "ghcr.io/astral-sh/uv:0.13.7"}
    assert set(gateway) == set(mcp)
    assert mcp == gateway


def test_license_is_a_declared_and_copied_build_input() -> None:
    # hatchling's license-files glob is silently empty when LICENSE is absent,
    # so pin both the declaration and the Dockerfile copy the app layer needs.
    project = pyproject()["project"]
    assert project["license-files"] == ["LICENSE"]
    assert (PROJECT / "LICENSE").is_file()
    dockerfile = (REPO / "docker" / "gateway-admin-mcp.Dockerfile").read_text(encoding="utf-8")
    copy = "COPY mcp/gateway-admin-mcp/LICENSE ./"
    assert copy in dockerfile
    assert dockerfile.index(copy) < dockerfile.index("uv pip install --no-deps --target=/install .")


def test_dockerfile_specific_ignore_keeps_the_admin_build_inputs() -> None:
    text = (REPO / "docker" / "gateway-admin-mcp.Dockerfile.dockerignore").read_text(
        encoding="utf-8"
    )
    assert ".env" in text.splitlines()
    # The admin image copies nested READMEs as hatchling build metadata, so
    # only the repository-root README is ignored.
    assert "/README.md" in text.splitlines()
    assert "README.md" not in {line.lstrip("!").strip() for line in text.splitlines()}
    assert "clients" not in {line.strip() for line in text.splitlines()}
    assert "mcp" not in {line.strip() for line in text.splitlines()}
