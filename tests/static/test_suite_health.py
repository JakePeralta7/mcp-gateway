"""Suite-health ratchets and baseline gates (hub ADR 0023).

The policy and baseline live in ``docs/development/suite-health.md``; the
machine-readable thresholds and registers live in
``docs/development/suite-health.json``. Every validation helper has a red-path
synthetic test here: config invariants, invariant/quarantine/slow-lane rules,
contract-surface mapping, new-test justification, diff-coverage fail-closed
paths (including non-Python files) and the CLI/resource failure paths.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import subprocess
from pathlib import Path

import yaml

from scripts import check_suite_health as suite_health

ROOT = Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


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
        "browser_critical_journeys",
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
    absent_test_key = {key: value for key, value in valid.items() if key != "test"}
    assert any(
        "names no test node" in message
        for message in suite_health.validate_quarantine([absent_test_key], today=today)
    )
    empty_test_key = {**valid, "test": "   "}
    assert any(
        "names no test node" in message
        for message in suite_health.validate_quarantine([empty_test_key], today=today)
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


def test_browser_journey_contract_map_requires_mentions_and_reports_unmapped(
    tmp_path: Path,
) -> None:
    """Browser journey ids need spec mentions and real operations; fails on drift."""
    e2e = tmp_path / "web" / "e2e"
    e2e.mkdir(parents=True)
    api = tmp_path / "web" / "src" / "api"
    api.mkdir(parents=True)
    (api / "operation-ids.json").write_text(
        json.dumps(["setup_status_api_setup_status_get"]), encoding="utf-8"
    )
    manifest = e2e / "journeys.json"

    def write_journey(operations: list[str]) -> None:
        manifest.write_text(
            json.dumps({"journeys": [{"id": "first-run-setup", "operations": operations}]}),
            encoding="utf-8",
        )

    write_journey(["setup_status_api_setup_status_get"])
    spec = e2e / "critical-journeys.spec.ts"
    spec.write_text('test("smoke", () => {});\n', encoding="utf-8")
    surface = {
        "id": "browser_critical_journeys",
        "source": "web/e2e/journeys.json",
        "require_item_mention": True,
        "test_roots": ["web/e2e"],
        "tests": ["web/e2e/critical-journeys.spec.ts"],
    }
    violations = suite_health.contract_surface_violations(surface, root=tmp_path)
    assert any("first-run-setup" in message for message in violations)
    spec.write_text('test("first-run-setup", () => {});\n', encoding="utf-8")
    assert suite_health.contract_surface_violations(surface, root=tmp_path) == []

    write_journey(["not_a_real_operation"])
    violations = suite_health.contract_surface_violations(surface, root=tmp_path)
    assert any("not_a_real_operation" in message for message in violations)
    write_journey([])
    violations = suite_health.contract_surface_violations(surface, root=tmp_path)
    assert any("lists no operations" in message for message in violations)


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


def test_validate_config_rejects_missing_or_inconsistent_thresholds(monkeypatch) -> None:
    """Config validation fails closed on missing, non-numeric or inconsistent fields."""
    config = copy.deepcopy(suite_health.load_config())
    assert suite_health.validate_config(config) == []

    missing_pytest = copy.deepcopy(config)
    del missing_pytest["baseline"]["measurements"]["tests/static"]["pytest_duration_seconds"]
    assert any(
        "pytest_duration_seconds" in message
        for message in suite_health.validate_config(missing_pytest)
    )

    bad_outer = copy.deepcopy(config)
    bad_outer["baseline"]["measurements"]["tests/static"]["outer_wall_seconds"] = "slow"
    assert any(
        "outer_wall_seconds" in message for message in suite_health.validate_config(bad_outer)
    )

    low_budget = copy.deepcopy(config)
    low_budget["ratchets"]["runtime_budget_seconds"]["tests/static"] = 10
    assert any(
        "below the recorded baseline" in message
        for message in suite_health.validate_config(low_budget)
    )

    with monkeypatch.context() as patch:
        patch.setattr(suite_health, "_yaml_workflow", lambda root, name: {"jobs": {"static": {}}})
        assert any("timeout-minutes" in message for message in suite_health.validate_config(config))
        patch.setattr(
            suite_health,
            "_yaml_workflow",
            lambda root, name: {"jobs": {"static": {"timeout-minutes": 5}}},
        )
        assert any(
            "below the static job timeout" in message
            for message in suite_health.validate_config(config)
        )

    zero_floor = copy.deepcopy(config)
    zero_floor["ratchets"]["mutation_floor_percent"]["app/mcps/filtering.py"] = 0
    assert any("1..100" in message for message in suite_health.validate_config(zero_floor))

    zero_evaluated = copy.deepcopy(config)
    entry = next(
        item
        for item in zero_evaluated["critical_modules"]
        if item["path"] == "app/mcps/filtering.py"
    )
    entry["mutation_evaluated"] = 0
    assert any(
        "mutation_evaluated must be a positive int" in message
        for message in suite_health.validate_config(zero_evaluated)
    )

    inconsistent_percent = copy.deepcopy(config)
    entry = next(
        item
        for item in inconsistent_percent["critical_modules"]
        if item["path"] == "app/mcps/filtering.py"
    )
    entry["mutation_percent"] = 99.0
    assert any(
        "does not match mutation_killed/mutation_evaluated" in message
        for message in suite_health.validate_config(inconsistent_percent)
    )

    killed_over = copy.deepcopy(config)
    entry = next(
        item for item in killed_over["critical_modules"] if item["path"] == "app/mcps/filtering.py"
    )
    entry["mutation_killed"] = entry["mutation_evaluated"] + 1
    assert any(
        "exceeds mutation_evaluated" in message
        for message in suite_health.validate_config(killed_over)
    )

    missing_killed = copy.deepcopy(config)
    entry = next(
        item
        for item in missing_killed["critical_modules"]
        if item["path"] == "app/mcps/filtering.py"
    )
    del entry["mutation_killed"]
    assert any(
        "mutation_killed must be a non-negative int" in message
        for message in suite_health.validate_config(missing_killed)
    )


def test_invariant_register_rejects_module_class_and_body_skips(tmp_path: Path) -> None:
    """Skip detection covers module pytestmark, class decorators and body skips."""
    module_file = tmp_path / "tests" / "static" / "test_module_skip.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text(
        "import pytest\n\n"
        "pytestmark = pytest.mark.skipif(True, reason='host skip')\n\n"
        "def test_good() -> None:\n"
        "    assert False\n",
        encoding="utf-8",
    )
    class_file = tmp_path / "tests" / "static" / "test_class_skip.py"
    class_file.write_text(
        "import pytest\n\n"
        "@pytest.mark.skip(reason='class skip')\n"
        "class TestSkipped:\n"
        "    def test_method(self) -> None:\n"
        "        assert False\n",
        encoding="utf-8",
    )
    body_file = tmp_path / "tests" / "static" / "test_body_skip.py"
    body_file.write_text(
        "import pytest\n\n"
        "def test_body_skip() -> None:\n"
        "    pytest.skip('skip')\n\n"
        "def test_body_importorskip() -> None:\n"
        "    pytest.importorskip('missing_dep')\n\n"
        "def test_body_xfail() -> None:\n"
        "    pytest.xfail('expected failure')\n",
        encoding="utf-8",
    )
    entries = [
        {
            "id": "module-skip",
            "property": "property",
            "test": "tests/static/test_module_skip.py::test_good",
        },
        {
            "id": "class-skip",
            "property": "property",
            "test": "tests/static/test_class_skip.py::TestSkipped::test_method",
        },
        {
            "id": "body-skip",
            "property": "property",
            "test": "tests/static/test_body_skip.py::test_body_skip",
        },
        {
            "id": "body-importorskip",
            "property": "property",
            "test": "tests/static/test_body_skip.py::test_body_importorskip",
        },
        {
            "id": "body-xfail",
            "property": "property",
            "test": "tests/static/test_body_skip.py::test_body_xfail",
        },
    ]
    violations = suite_health.validate_invariants(entries, root=tmp_path)
    for entry in entries:
        assert any(entry["id"] in message and "skipped" in message for message in violations)


def test_non_python_nodeid_with_symbol_is_rejected(tmp_path: Path) -> None:
    """Non-Python surfaces accept file paths only; symbol suffixes fail validation."""
    web_file = tmp_path / "web" / "src" / "sample.ts"
    web_file.parent.mkdir(parents=True)
    web_file.write_text("export const x = 1;\n", encoding="utf-8")
    assert suite_health.test_node_exists("web/src/sample.ts", root=tmp_path)
    assert not suite_health.test_node_exists("web/src/sample.ts::test_symbol", root=tmp_path)


def test_slow_lane_validates_baseline_exemptions() -> None:
    """Baseline slow exemptions need real unmarked tests and a reason; fail if stale."""
    config = copy.deepcopy(suite_health.load_config())
    assert suite_health.validate_slow_lane(config) == []
    missing_test = copy.deepcopy(config)
    missing_test["ratchets"]["slow_lane"]["baseline_exemptions"] = [
        {"test": "tests/static/test_missing.py::test_missing", "reason": "stale"}
    ]
    assert any(
        "missing test" in message for message in suite_health.validate_slow_lane(missing_test)
    )
    missing_reason = copy.deepcopy(config)
    missing_reason["ratchets"]["slow_lane"]["baseline_exemptions"] = [
        {
            "test": (
                "tests/static/test_suite_health.py::test_repository_suite_health_ratchets_pass"
            ),
            "reason": " ",
        }
    ]
    assert any(
        "has no reason" in message for message in suite_health.validate_slow_lane(missing_reason)
    )


def test_new_test_gate_rejects_unresolvable_explicit_base() -> None:
    """An explicit new-test base ref must resolve; fails instead of falling back."""
    violations = suite_health.validate_new_tests("refs/heads/definitely-missing-ref", root=ROOT)
    assert any("explicit new-test base ref" in message for message in violations)


def test_diff_coverage_gate_fails_closed_and_checks_non_python(tmp_path: Path) -> None:
    """Diff coverage rejects missing/invalid reports and unmeasured non-Python files."""
    docs = tmp_path / "docs" / "development"
    docs.mkdir(parents=True)
    (docs / "suite-health.json").write_text(
        json.dumps(
            {"ratchets": {"diff_coverage": {"percent": 80, "include": ["app/", "web/src/"]}}}
        ),
        encoding="utf-8",
    )
    app_file = tmp_path / "app" / "a.py"
    app_file.parent.mkdir(parents=True)
    app_file.write_text("x = 1\ny = 2\n", encoding="utf-8")
    web_file = tmp_path / "web" / "src" / "a.ts"
    web_file.parent.mkdir(parents=True)
    web_file.write_text("export const a = 1;\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    app_file.write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    web_file.write_text("export const a = 1;\nexport const b = 2;\n", encoding="utf-8")

    missing_report = tmp_path / "missing-coverage.json"
    assert any(
        "cannot read coverage report" in message
        for message in suite_health.diff_coverage_violations(base, missing_report, root=tmp_path)
    )
    invalid_shape = tmp_path / "bad-shape.json"
    invalid_shape.write_text(json.dumps({"files": []}), encoding="utf-8")
    assert any(
        "no files mapping" in message
        for message in suite_health.diff_coverage_violations(base, invalid_shape, root=tmp_path)
    )
    app_only = tmp_path / "app-only.json"
    app_only.write_text(
        json.dumps({"files": {"app/a.py": {"executed_lines": [1, 2, 3], "missing_lines": []}}}),
        encoding="utf-8",
    )
    non_python_violations = suite_health.diff_coverage_violations(base, app_only, root=tmp_path)
    assert any("web/src/a.ts" in message for message in non_python_violations)
    below_threshold = tmp_path / "below.json"
    below_threshold.write_text(
        json.dumps(
            {
                "files": {
                    "app/a.py": {"executed_lines": [1, 2], "missing_lines": [3]},
                    "web/src/a.ts": {"executed_lines": [1, 2], "missing_lines": []},
                }
            }
        ),
        encoding="utf-8",
    )
    threshold_violations = suite_health.diff_coverage_violations(
        base, below_threshold, root=tmp_path
    )
    assert any("app/a.py" in message for message in threshold_violations)
    covered = tmp_path / "covered.json"
    covered.write_text(
        json.dumps(
            {
                "files": {
                    "app/a.py": {"executed_lines": [1, 2, 3], "missing_lines": []},
                    "web/src/a.ts": {"executed_lines": [1, 2], "missing_lines": []},
                }
            }
        ),
        encoding="utf-8",
    )
    assert suite_health.diff_coverage_violations(base, covered, root=tmp_path) == []


def test_check_all_reports_missing_policy_and_config(tmp_path: Path) -> None:
    """Aggregate checks report missing policy and unreadable config; fail closed."""
    violations = suite_health.check_all(root=tmp_path)
    assert any("missing suite-health policy document" in message for message in violations)
    assert any("cannot load" in message for message in violations)


def test_cli_main_failure_paths(monkeypatch, capsys) -> None:
    """The CLI returns 1 when diff-coverage, new-test or check paths fail."""
    monkeypatch.setattr(suite_health, "diff_coverage_violations", lambda *args, **kwargs: ["boom"])
    assert suite_health.main(["--diff-coverage", "HEAD", "ignored.json"]) == 1
    assert "diff coverage failed" in capsys.readouterr().err
    assert suite_health.main(["--new-test-base", "refs/heads/definitely-missing-ref"]) == 1
    assert "new-test gate failed" in capsys.readouterr().err
    monkeypatch.setattr(suite_health, "check_all", lambda *args, **kwargs: ["boom"])
    monkeypatch.setattr(suite_health, "load_config", lambda: {})
    monkeypatch.setattr(suite_health, "test_count_report", lambda config=None: [])
    assert suite_health.main(["--check"]) == 1
    assert "suite-health checks failed" in capsys.readouterr().err
