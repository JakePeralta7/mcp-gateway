"""Packaging metadata and the wheel-shape gate."""

from __future__ import annotations

import io
import tarfile
import tomllib
import zipfile
from pathlib import Path

from scripts import check_wheel

PROJECT = Path(__file__).resolve().parents[1]


def _pyproject() -> dict:
    return tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))


def test_distribution_identity() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "mcp-gateway-client"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.14"


def test_runtime_dependencies_are_exactly_pinned_runtime_set() -> None:
    dependencies = _pyproject()["project"]["dependencies"]
    assert dependencies == [
        "httpx>=0.28.1,<1",
        "pydantic>=2.14.4,<3",
        "quoin-client==0.1.0",
    ]


def test_the_package_ships_py_typed_and_no_tests() -> None:
    package = PROJECT / "src" / "mcp_gateway_client"
    assert (package / "py.typed").is_file()
    assert not list(package.rglob("test_*.py"))


def test_the_wheel_check_script_exists() -> None:
    assert (PROJECT / "scripts" / "check_wheel.py").is_file()


def test_the_lockfile_is_committed_independently() -> None:
    assert (PROJECT / "uv.lock").is_file()
    assert not (PROJECT / ".." / ".." / "pyproject.toml").samefile(PROJECT / "pyproject.toml")


def test_wheel_check_delegates_generic_inspection_to_shared_package() -> None:
    source = (PROJECT / "scripts" / "check_wheel.py").read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    assert "import tarfile" not in source
    assert "import zipfile" not in source
    spec = check_wheel.DIST_SPEC
    assert check_wheel.DISTRIBUTION == spec.distribution == "mcp-gateway-client"
    assert check_wheel.VERSION == spec.version == _pyproject()["project"]["version"]
    assert spec.package == "mcp_gateway_client"
    assert spec.expected_python == ">=3.14"
    assert set(spec.required_dependencies) == {"httpx", "pydantic", "quoin-client"}


def _sdist(tmp_path: Path, relative_names: list[str]) -> Path:
    archive = tmp_path / "mcp_gateway_client-0.1.0.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name in relative_names:
            payload = b"x"
            info = tarfile.TarInfo(f"mcp_gateway_client-0.1.0/{name}")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return archive


_REQUIRED_SDIST = [
    "PKG-INFO",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "src/mcp_gateway_client/py.typed",
    "src/mcp_gateway_client/models/_generated.py",
]


def test_a_clean_sdist_passes(tmp_path: Path) -> None:
    archive = _sdist(
        tmp_path,
        [*_REQUIRED_SDIST, "tests/test_client.py", "scripts/check_wheel.py", "uv.lock"],
    )
    assert check_wheel.check_sdist(archive) == []


def test_the_sdist_check_rejects_caches_and_dotenv(tmp_path: Path) -> None:
    archive = _sdist(
        tmp_path,
        [
            *_REQUIRED_SDIST,
            ".import_linter_cache/meta.json",
            ".env",
            "src/mcp_gateway_client/__pycache__/client.cpython-314.pyc",
        ],
    )
    problems = check_wheel.check_sdist(archive)
    assert any("forbidden sdist entries" in problem for problem in problems)
    rendered = "\n".join(problems)
    assert ".import_linter_cache" in rendered
    assert ".env" in rendered
    assert "__pycache__" in rendered


def test_the_sdist_check_rejects_the_transient_generated_check_file(tmp_path: Path) -> None:
    archive = _sdist(
        tmp_path,
        [*_REQUIRED_SDIST, "src/mcp_gateway_client/models/_generated.check.py"],
    )
    problems = check_wheel.check_sdist(archive)
    assert any(
        "forbidden sdist entries" in problem and "_generated.check.py" in problem
        for problem in problems
    )


_REQUIRED_WHEEL = [
    "mcp_gateway_client/__init__.py",
    "mcp_gateway_client/py.typed",
    "mcp_gateway_client/client.py",
    "mcp_gateway_client/models/_generated.py",
    "mcp_gateway_client/registry.py",
]

_WHEEL_METADATA = (
    "Metadata-Version: 2.4\n"
    "Name: mcp-gateway-client\n"
    "Version: 0.1.0\n"
    "Requires-Python: >=3.14\n"
    "Requires-Dist: httpx>=0.28.1,<1\n"
    "Requires-Dist: pydantic>=2.14.4,<3\n"
    "Requires-Dist: quoin-client==0.1.0\n"
)


def _wheel(
    tmp_path: Path,
    *,
    entries: list[str] | None = None,
    metadata: str = _WHEEL_METADATA,
) -> Path:
    archive = tmp_path / "mcp_gateway_client-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(archive, "w") as wheel:
        for entry in _REQUIRED_WHEEL if entries is None else entries:
            wheel.writestr(entry, "x")
        wheel.writestr("mcp_gateway_client-0.1.0.dist-info/METADATA", metadata)
    return archive


def test_a_clean_wheel_passes(tmp_path: Path) -> None:
    assert check_wheel.check_wheel(_wheel(tmp_path)) == []


def test_the_wheel_check_rejects_tests_and_missing_dependency(tmp_path: Path) -> None:
    wheel = _wheel(
        tmp_path,
        entries=[*_REQUIRED_WHEEL, "tests/test_client.py"],
        metadata=_WHEEL_METADATA.replace("Requires-Dist: pydantic>=2.14.4,<3\n", ""),
    )
    problems = check_wheel.check_wheel(wheel)
    rendered = "\n".join(problems)
    assert "forbidden wheel entries" in rendered
    assert "tests/test_client.py" in rendered
    assert "METADATA does not require pydantic" in rendered
