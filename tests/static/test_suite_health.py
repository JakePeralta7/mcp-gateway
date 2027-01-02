"""Suite-health ratchets and baseline gates (hub ADR 0023).

The policy and baseline live in ``docs/development/suite-health.md``; the
machine-readable thresholds and registers live in
``docs/development/suite-health.json``. Every validation helper has a failing
path exercised here with synthetic inputs, so a register check that cannot fail
is not a gate.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import yaml

from scripts import check_suite_health as suite_health

ROOT = Path(__file__).resolve().parents[2]


def test_repository_suite_health_ratchets_pass() -> None:
    """The repository passes every suite-health ratchet; fails on drift."""
    violations = suite_health.check_all()
    assert violations == [], "\n".join(violations)


def test_policy_document_has_required_ratchet_sections() -> None:
    """The policy document references ADR 0023 and every section; fails if stale."""
    violations = suite_health.check_policy_document()
    assert violations == [], "\n".join(violations)
    text = (ROOT / "docs" / "development" / "suite-health.md").read_text(encoding="utf-8")
    assert "0023-test-suite-right-sizing" in text
    assert "ADR 0023" in text


def test_required_contract_surfaces_are_configured() -> None:
    """The contract-surface map names every public surface; fails if removed."""
    config = suite_health.load_config()
    ids = {surface["id"] for surface in config["contract_map"]}
    assert {
        "public_api_operations",
        "admin_mcp_tools",
        "client_public_exports",
        "web_api_operations",
        "agent_mcp_protocol",
    } <= ids


def test_quarantine_requires_owner_and_bounded_expiry() -> None:
    """Quarantine needs an owner and bounded expiry; fails on expired entries."""
    today = dt.date(2027, 1, 2)
    node = "tests/static/test_suite_health.py::test_repository_suite_health_ratchets_pass"
    valid = {
        "id": "flaky-1",
        "test": node,
        "owner": "gateway-team",
        "reason": "known host timing",
        "expires": "2027-02-01",
    }
    assert suite_health.validate_quarantine([valid], today=today) == []
    missing_owner = {**valid, "owner": " "}
    assert any(
        "owner" in message
        for message in suite_health.validate_quarantine([missing_owner], today=today)
    )
    placeholder_owner = {**valid, "owner": "tbd"}
    assert any(
        "owner" in message
        for message in suite_health.validate_quarantine([placeholder_owner], today=today)
    )
    expired = {**valid, "expires": "2026-12-31"}
    assert any(
        "expired" in message for message in suite_health.validate_quarantine([expired], today=today)
    )
    too_far = {**valid, "expires": "2027-09-01"}
    assert any(
        "window" in message for message in suite_health.validate_quarantine([too_far], today=today)
    )
    missing_test = {**valid, "test": "tests/static/test_missing.py::test_missing"}
    assert any(
        "missing test" in message
        for message in suite_health.validate_quarantine([missing_test], today=today)
    )


def test_invariant_register_rejects_missing_skipped_and_duplicate(tmp_path: Path) -> None:
    """Invariants must name real non-skipped tests; fails on skips or duplicates."""
    test_file = tmp_path / "tests" / "static" / "test_sample.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "import pytest\n\n"
        "def test_good() -> None:\n"
        "    assert True is False\n\n"
        "@pytest.mark.skip(reason='flaky')\n"
        "def test_skipped() -> None:\n"
        "    assert False\n",
        encoding="utf-8",
    )
    good = {
        "id": "inv-1",
        "property": "A property",
        "test": "tests/static/test_sample.py::test_good",
    }
    assert suite_health.validate_invariants([good], root=tmp_path) == []
    missing = {**good, "id": "inv-2", "test": "tests/static/test_sample.py::test_missing"}
    assert any(
        "missing test" in message
        for message in suite_health.validate_invariants([good, missing], root=tmp_path)
    )
    skipped = {**good, "id": "inv-3", "test": "tests/static/test_sample.py::test_skipped"}
    assert any(
        "skipped" in message
        for message in suite_health.validate_invariants([skipped], root=tmp_path)
    )
    duplicate = {**good, "test": "tests/static/test_sample.py::test_good"}
    assert any(
        "duplicated" in message
        for message in suite_health.validate_invariants([good, duplicate], root=tmp_path)
    )


def test_contract_map_detects_unmapped_public_operation(tmp_path: Path) -> None:
    """A new public operation without a test mapping fails the surface gate."""
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "openapi-v1.json").write_text(
        json.dumps(
            {
                "paths": {
                    "/api/v1/me": {
                        "get": {"operationId": "getMe"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    test_file = tmp_path / "tests" / "static" / "test_surface.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "def test_me_endpoint() -> None:\n"
        '    """Covers getMe; fails if the route disappears."""\n'
        "    assert '/api/v1/me' == '/api/v1/me'\n",
        encoding="utf-8",
    )
    surface = {
        "id": "public_api_operations",
        "source": "contracts/openapi-v1.json",
        "require_item_mention": True,
        "test_roots": ["tests"],
        "tests": ["tests/static/test_surface.py"],
        "item_overrides": {},
    }
    assert suite_health.contract_surface_violations(surface, root=tmp_path) == []
    (contracts / "openapi-v1.json").write_text(
        json.dumps(
            {
                "paths": {
                    "/api/v1/me": {"get": {"operationId": "getMe"}},
                    "/api/v1/new": {"get": {"operationId": "getNewThing"}},
                }
            }
        ),
        encoding="utf-8",
    )
    violations = suite_health.contract_surface_violations(surface, root=tmp_path)
    assert any("getNewThing" in message for message in violations)
    surface_with_override = {
        **surface,
        "item_overrides": {"getNewThing": ["tests/static/test_surface.py"]},
    }
    assert suite_health.contract_surface_violations(surface_with_override, root=tmp_path) == []


def test_slow_lane_flags_slow_test_left_in_pr_gate(tmp_path: Path) -> None:
    """A slow-marked test in the PR gate or missing from nightly fails."""
    (tmp_path / "tests" / "static").mkdir(parents=True)
    (tmp_path / "tests" / "static" / "test_slow.py").write_text(
        "import pytest\n\n@pytest.mark.slow\ndef test_very_slow() -> None:\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "backend.yml").write_text(
        yaml.safe_dump(
            {
                "jobs": {
                    "e2e-full": {"steps": []},
                    "e2e": {
                        "strategy": {"matrix": {"include": [{"paths": "tests/e2e/test_auth.py"}]}}
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        'markers = ["slow: nightly only"]\n',
        encoding="utf-8",
    )
    config = {
        "ratchets": {
            "slow_lane": {
                "nightly_job": "e2e-full",
                "nightly_tests": [],
            }
        }
    }
    violations = suite_health.validate_slow_lane(config, root=tmp_path)
    assert any("not listed" in message for message in violations)
    assert any("PR gate" in message for message in violations)
    configured = {
        "ratchets": {
            "slow_lane": {
                "nightly_job": "e2e-full",
                "nightly_tests": ["tests/static/test_slow.py::test_very_slow"],
            }
        }
    }
    still_gated = suite_health.validate_slow_lane(configured, root=tmp_path)
    assert still_gated and all("not listed" not in message for message in still_gated)
    assert any("PR gate" in message for message in still_gated)


def test_new_test_gate_rejects_bad_and_accepts_documented_assertion() -> None:
    """The new-test gate requires a failure docstring and real assertion."""
    good = (
        "def test_rejects_bad_token() -> None:\n"
        '    """Rejects a forged token; fails if validation is skipped."""\n'
        "    assert check('bad') is False\n"
    )
    assert suite_health.validate_added_test_functions(good, {1, 2, 3, 4}, "tests/x.py") == []
    missing_doc = "def test_no_doc() -> None:\n    assert check('bad') is False\n"
    assert any(
        "docstring" in message
        for message in suite_health.validate_added_test_functions(missing_doc, {1, 2}, "tests/x.py")
    )
    weak_doc = (
        "def test_weak_doc() -> None:\n"
        '    """Checks the thing."""\n'
        "    assert check('bad') is False\n"
    )
    assert any(
        "failure mode" in message
        for message in suite_health.validate_added_test_functions(weak_doc, {1, 2, 3}, "tests/x.py")
    )
    tautology = (
        "def test_tautology() -> None:\n"
        '    """Protects an invariant; fails if broken."""\n'
        "    assert True\n"
    )
    assert any(
        "tautological" in message
        for message in suite_health.validate_added_test_functions(
            tautology, {1, 2, 3}, "tests/x.py"
        )
    )
    mock_only = (
        "def test_mock_only(mock) -> None:\n"
        '    """Protects call order; fails if the mock is not called."""\n'
        "    mock.assert_called_once()\n"
    )
    assert any(
        "observable assertion" in message
        for message in suite_health.validate_added_test_functions(
            mock_only, {1, 2, 3}, "tests/x.py"
        )
    )
    untouched = "def test_old() -> None:\n    assert check('bad') is False\n"
    assert suite_health.validate_added_test_functions(untouched, {99}, "tests/x.py") == []


def test_diff_coverage_computation_and_threshold() -> None:
    """Diff coverage counts changed executable lines; fails below threshold."""
    coverage = {
        "files": {
            "app/a.py": {"executed_lines": [2, 5], "missing_lines": [3, 4, 6]},
        }
    }
    percent, per_file = suite_health.compute_diff_coverage({"app/a.py": {2, 3, 4}}, coverage)
    assert per_file["app/a.py"] == (1, 3)
    assert percent == 33.33333333333333
    missing_file_percent, missing_file = suite_health.compute_diff_coverage(
        {"app/missing.py": {1, 2}}, coverage
    )
    assert missing_file_percent == 0.0
    assert missing_file["app/missing.py"] == (0, 2)
    no_changes, _ = suite_health.compute_diff_coverage({}, coverage)
    assert no_changes == 100.0
    config = suite_health.load_config()
    assert config["ratchets"]["diff_coverage"]["percent"] == 80


def test_static_runtime_hook_reads_the_configured_budget() -> None:
    """The conftest budget hook reads the ratchet config; fails if unwired."""
    conftest = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "pytest_sessionfinish" in conftest
    assert "runtime_budget_seconds" in conftest
    config = suite_health.load_config()
    budget = config["ratchets"]["runtime_budget_seconds"]["tests/static"]
    assert isinstance(budget, int) and budget > 0


def test_soft_test_count_report_lists_current_counts() -> None:
    """The soft count report observes every suite; fails if a suite is missing."""
    report = suite_health.test_count_report()
    assert len(report) == 5
    joined = "\n".join(report)
    for suite in ("tests/static", "tests/e2e", "clients/python", "mcp/gateway-admin-mcp", "web"):
        assert f"{suite}:" in joined
