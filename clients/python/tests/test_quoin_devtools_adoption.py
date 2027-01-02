"""Adoption contract for shared ``quoin-devtools`` client tooling.

The client keeps its repo paths, generator configuration/model policy,
operation registry, contract allowlist/checks and wheel/sdist policy; generic
codegen invocation/freshness, contract-check building blocks and
distribution inspection come from the exact-pinned package.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from quoin_devtools import client as shared_client

import scripts.check_openapi_contract as contract_check
import scripts.check_wheel as check_wheel
import scripts.generate_models as generate_models

PROJECT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT / "scripts"


def test_quoin_devtools_dev_pin_and_pypi_lock() -> None:
    project = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    dev_dependencies = project["dependency-groups"]["dev"]
    quoin = [
        dependency
        for dependency in dev_dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-devtools")
    ]
    assert quoin == ["quoin-devtools==0.1.0"]
    lock = tomllib.loads((PROJECT / "uv.lock").read_text(encoding="utf-8"))
    packages = [entry for entry in lock["package"] if entry["name"] == "quoin-devtools"]
    assert len(packages) == 1
    package = packages[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    assert package.get("dependencies", []) == []
    assert package["wheels"], "uv.lock carries no hashed wheel for quoin-devtools"


def test_generate_models_delegates_generic_codegen_to_shared_package() -> None:
    source = (SCRIPTS / "generate_models.py").read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    assert isinstance(generate_models.CODEGEN_CONFIG, shared_client.CodegenConfig)
    assert generate_models.ROOT == ROOT
    for duplicate in (
        "import subprocess",
        "import tempfile",
        "def _ruff(",
    ):
        assert duplicate not in source, duplicate


def test_contract_check_delegates_generic_helpers_to_shared_package() -> None:
    source = (SCRIPTS / "check_openapi_contract.py").read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    assert contract_check.ContractReport is shared_client.ContractReport
    for duplicate in (
        "def _schema_index(",
        "def _resolve_ref(",
        "def _normalize(",
        "def _is_root_model(",
        "def _check_root_items(",
        "def _declared_path_parameters(",
        "def _check_path_parameters(",
    ):
        assert duplicate not in source, duplicate


def test_check_wheel_delegates_generic_inspection_to_shared_package() -> None:
    """Wheel checks delegate generic inspection to the shared package; fails if duplicated."""
    source = (SCRIPTS / "check_wheel.py").read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    spec = check_wheel.DIST_SPEC
    assert check_wheel.DISTRIBUTION == spec.distribution == "mcp-gateway-client"
    assert check_wheel.VERSION == spec.version == "0.1.0"
    assert spec.package == "mcp_gateway_client"
    assert spec.expected_python == ">=3.14"
    assert set(spec.required_dependencies) == {"httpx", "pydantic", "quoin-client"}
    assert check_wheel.PROJECT_DIR == PROJECT
    for duplicate in ("import tarfile", "import zipfile", "class DistributionSpec"):
        assert duplicate not in source, duplicate
