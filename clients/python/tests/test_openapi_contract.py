"""The registry covers the committed public contract exactly."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from mcp_gateway_client.operations import default_registry
from scripts import check_openapi_contract
from scripts.check_openapi_contract import (
    API_PREFIX,
    EXCLUDED_FRAGMENTS,
    check_contract,
)

ROOT = Path(__file__).resolve().parents[3]


def _snapshot() -> dict:
    return json.loads((ROOT / "contracts" / "openapi-v1.json").read_text(encoding="utf-8"))


def test_the_registry_matches_the_public_contract() -> None:
    report = check_contract(default_registry(), _snapshot())
    assert report.failures == []
    assert report.warnings == []
    assert report.registered == 57
    assert report.typed == frozenset(default_registry().ids())


def test_the_contract_is_bearer_only_versioned_and_excludes_private_families() -> None:
    snapshot = _snapshot()
    assert set(snapshot["components"]["securitySchemes"]) == {"bearerAuth"}
    for path in snapshot["paths"]:
        assert path.startswith(API_PREFIX + "/")
        for fragment in EXCLUDED_FRAGMENTS:
            assert fragment not in path


def test_a_registered_operation_missing_from_the_contract_fails() -> None:
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/me"].pop("get")
    report = check_contract(default_registry(), snapshot)
    assert any("missing from contracts/openapi-v1.json" in failure for failure in report.failures)


def test_an_unregistered_contract_operation_fails() -> None:
    snapshot = _snapshot()
    operation = copy.deepcopy(snapshot["paths"]["/api/v1/me"]["get"])
    operation["operationId"] = "getHealth"
    snapshot["paths"]["/api/v1/health"] = {"get": operation}
    report = check_contract(default_registry(), snapshot)
    assert any(
        "GET /api/v1/health is in the contract but not registered" in failure
        for failure in report.failures
    )


def test_an_operation_id_rename_fails() -> None:
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/me"]["get"]["operationId"] = "renamed"
    report = check_contract(default_registry(), snapshot)
    assert any("contract operationId is 'renamed'" in failure for failure in report.failures)


def test_a_non_bearer_operation_fails() -> None:
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/me"]["get"]["security"] = []
    report = check_contract(default_registry(), snapshot)
    assert any("not bearerAuth-only" in failure for failure in report.failures)


def test_a_missing_path_parameter_declaration_fails() -> None:
    snapshot = _snapshot()
    operation = snapshot["paths"]["/api/v1/workspaces/{workspace_id}"]["get"]
    operation.pop("parameters", None)
    report = check_contract(default_registry(), snapshot)
    assert any(
        "path parameter 'workspace_id' is not declared in the contract operation" in failure
        for failure in report.failures
    )


def test_a_missing_request_body_fails_for_a_registered_request_model() -> None:
    snapshot = _snapshot()
    for item in snapshot["paths"].values():
        for operation in item.values():
            operation.pop("requestBody", None)
    report = check_contract(default_registry(), snapshot)
    assert any(
        "registry declares a request model but the contract has no request body" in failure
        for failure in report.failures
    )


def test_a_missing_success_response_fails() -> None:
    snapshot = _snapshot()
    operation = snapshot["paths"]["/api/v1/me"]["get"]
    for code in [code for code in operation["responses"] if str(code).startswith("2")]:
        del operation["responses"][code]
    report = check_contract(default_registry(), snapshot)
    assert any("contract declares no 2xx response" in failure for failure in report.failures)


def test_contract_report_comes_from_shared_package() -> None:
    from quoin_devtools import client as shared_client

    assert check_openapi_contract.ContractReport is shared_client.ContractReport
