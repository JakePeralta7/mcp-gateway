"""Check the suite-health baseline and ratchets (hub ADR 0023).

The human-readable policy and baseline live in
``docs/development/suite-health.md``; the machine-readable thresholds, critical
module floors, invariants register, quarantine register and contract-surface
map live beside it in ``docs/development/suite-health.json``.

Usage::

    uv run python scripts/check_suite_health.py --check
    uv run python scripts/check_suite_health.py --new-test-base origin/main
    uv run python scripts/check_suite_health.py --diff-coverage origin/main coverage.json

``--check`` is the service-free gate run by ``tests/static/test_suite_health.py``
(and therefore by CI and ``tools/verify.py``).  It validates:

* the policy document references hub ADR 0023 and every ratchet section;
* thresholds are positive and the static runtime budget is below the CI job
  timeout while covering the recorded baseline;
* the invariants register points at real, non-skipped tests;
* the quarantine register carries an owner, a reason and an expiry within the
  configured window, with no expired entries;
* the contract-surface map covers every public API operation, admin MCP tool,
  client public export and web/admin API surface, so new surface cannot ship
  without a mapped test;
* no test marked ``slow`` is in the pull-request gating matrix, and every
  slow-marked test is listed in the nightly slow lane;
* tests added since the base commit carry a behaviour/failure docstring and an
  observable assertion (the new-test gate).

Every check has a failing path; ``tests/static/test_suite_health.py`` exercises
those paths with synthetic inputs.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path("docs/development/suite-health.json")
POLICY_DOC = Path("docs/development/suite-health.md")
TEST_ROOTS = ("tests", "clients/python/tests", "mcp/gateway-admin-mcp/tests")
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})
REQUIRED_DOC_TERMS = (
    "ADR 0023",
    "Runtime budget",
    "Slow lane",
    "Flake",
    "Diff coverage",
    "Mutation",
    "Invariants register",
    "Contract-surface map",
    "New-test gate",
)
_FAILURE_DOCSTRING = re.compile(
    r"(?i)\b(fail|fails|failing|failure|reject|rejects|protect|protects|regress|regression|"
    r"never|must|prevent|prevents|guard|guards|refus|refuses|denies|denied|expire|"
    r"expires|drop|drops|skip|skips|bound|bounds|cap|caps|isolat|isolates|idempoten|"
    r"loss|leak|leaks|fr[a-z]*aud|bypass|bypasses)\b"
)
# -- loading and small helpers -------------------------------------------------


def load_config(root: Path = ROOT) -> dict[str, Any]:
    return json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_parametrization(nodeid: str) -> str:
    return nodeid.split("[", 1)[0]


def _node_parts(nodeid: str) -> tuple[str, list[str]]:
    parts = _strip_parametrization(nodeid).split("::")
    return parts[0], parts[1:]


def _find_function(
    tree: ast.Module, parts: list[str]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    body: list[ast.stmt] = tree.body
    target: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for index, name in enumerate(parts):
        if index < len(parts) - 1:
            found = next(
                (node for node in body if isinstance(node, ast.ClassDef) and node.name == name),
                None,
            )
            if found is None:
                return None
            body = found.body
        else:
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                    target = node
                    break
    return target


def test_node_exists(nodeid: str, root: Path = ROOT) -> bool:
    """True when ``path`` or ``path::func`` / ``path::Class::method`` exists."""
    file_part, parts = _node_parts(nodeid)
    path = root / file_part
    if not path.is_file():
        return False
    if not parts:
        return True
    if path.suffix != ".py":
        return True
    tree = ast.parse(_read(path), filename=str(path))
    return _find_function(tree, parts) is not None


def _skip_reason(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    for decorator in node.decorator_list:
        text = ast.unparse(decorator)
        if "skip" in text or "xfail" in text:
            return text
    return None


def test_node_skipped(nodeid: str, root: Path = ROOT) -> str | None:
    file_part, parts = _node_parts(nodeid)
    path = root / file_part
    if not path.is_file() or path.suffix != ".py" or not parts:
        return None
    tree = ast.parse(_read(path), filename=str(path))
    node = _find_function(tree, parts)
    if node is None:
        return None
    return _skip_reason(node)


def _iter_test_functions(
    tree: ast.Module,
) -> Iterable[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and child.name.startswith("test_"):
                    yield f"{node.name}::{child.name}", child


def _yaml_workflow(root: Path, name: str) -> dict[str, Any]:
    return yaml.safe_load(_read(root / ".github" / "workflows" / name))


# -- policy and ratchet config -------------------------------------------------


def check_policy_document(root: Path = ROOT) -> list[str]:
    path = root / POLICY_DOC
    if not path.is_file():
        return [f"missing suite-health policy document: {POLICY_DOC}"]
    text = _read(path)
    violations = [
        f"{POLICY_DOC} does not mention {term!r}" for term in REQUIRED_DOC_TERMS if term not in text
    ]
    if "0023-test-suite-right-sizing" not in text:
        violations.append(
            f"{POLICY_DOC} does not reference the hub ADR file 0023-test-suite-right-sizing"
        )
    return violations


def validate_config(config: dict[str, Any], root: Path = ROOT) -> list[str]:
    violations: list[str] = []
    ratchets = config.get("ratchets") or {}
    baseline = config.get("baseline") or {}
    if not ratchets:
        return ["suite-health config has no ratchets section"]
    if not baseline:
        violations.append("suite-health config has no baseline section")

    runtime = ratchets.get("runtime_budget_seconds") or {}
    static_budget = runtime.get("tests/static")
    if not isinstance(static_budget, int) or static_budget <= 0:
        violations.append("ratchets.runtime_budget_seconds['tests/static'] must be a positive int")
    else:
        recorded = (baseline.get("measurements") or {}).get("tests/static") or {}
        recorded_seconds = recorded.get("wall_seconds")
        if isinstance(recorded_seconds, (int, float)) and static_budget < recorded_seconds:
            violations.append(
                f"static runtime budget {static_budget}s is below the recorded baseline "
                f"{recorded_seconds}s"
            )
        workflow = _yaml_workflow(root, "backend.yml")
        job_timeout = workflow["jobs"]["static"].get("timeout-minutes")
        if isinstance(job_timeout, int) and static_budget >= job_timeout * 60:
            violations.append(
                f"static runtime budget {static_budget}s must stay below the static job "
                f"timeout ({job_timeout * 60}s)"
            )

    slow_threshold = ratchets.get("slow_test_threshold_seconds")
    if not isinstance(slow_threshold, int) or slow_threshold <= 0:
        violations.append("ratchets.slow_test_threshold_seconds must be a positive int")

    flake = ratchets.get("flake_budget") or {}
    if flake.get("new_flakes_allowed") != 0:
        violations.append("ratchets.flake_budget.new_flakes_allowed must be 0")
    max_days = flake.get("quarantine_max_days")
    if not isinstance(max_days, int) or max_days <= 0:
        violations.append("ratchets.flake_budget.quarantine_max_days must be a positive int")

    diff_cov = ratchets.get("diff_coverage") or {}
    percent = diff_cov.get("percent")
    if not isinstance(percent, int) or not 1 <= percent <= 100:
        violations.append("ratchets.diff_coverage.percent must be an int in 1..100")
    include = diff_cov.get("include") or []
    if not include:
        violations.append("ratchets.diff_coverage.include must list covered source roots")
    for prefix in include:
        if not (root / prefix.rstrip("/")).exists():
            violations.append(f"diff_coverage.include path does not exist: {prefix}")

    floors = ratchets.get("mutation_floor_percent") or {}
    if not floors:
        violations.append("ratchets.mutation_floor_percent must set floors for critical modules")
    for module, floor in floors.items():
        if not (root / module).is_file():
            violations.append(f"mutation floor names a missing module: {module}")
        if not isinstance(floor, int) or not 0 <= floor <= 100:
            violations.append(f"mutation floor for {module} must be an int in 0..100")

    critical = config.get("critical_modules") or []
    if not 3 <= len(critical) <= 5:
        violations.append(
            "critical_modules must contain 3-5 modules for the ADR 0023 baseline, "
            f"got {len(critical)}"
        )
    seen_modules: set[str] = set()
    for entry in critical:
        module = entry.get("path")
        if module in seen_modules:
            violations.append(f"duplicate critical module: {module}")
        seen_modules.add(module)
        if not module or not (root / module).is_file():
            violations.append(f"critical module does not exist: {module}")
            continue
        if module not in floors:
            violations.append(f"critical module {module} has no ratchets.mutation_floor_percent")
        tests = entry.get("tests") or []
        if not tests:
            violations.append(f"critical module {module} has no mapped tests")
        for nodeid in tests:
            if not test_node_exists(nodeid, root):
                violations.append(f"critical module {module} maps a missing test: {nodeid}")
        for measured in ("coverage_percent", "mutation_percent"):
            value = entry.get(measured)
            if not isinstance(value, (int, float)) or not 0 <= value <= 100:
                violations.append(f"critical module {module} has invalid {measured}: {value!r}")
        floor = floors.get(module)
        mutation = entry.get("mutation_percent")
        if isinstance(floor, int) and isinstance(mutation, (int, float)) and mutation < floor:
            violations.append(
                f"critical module {module} mutation {mutation}% is below its floor {floor}%"
            )

    ceilings = ratchets.get("soft_test_count_ceiling") or {}
    if not ceilings:
        violations.append("ratchets.soft_test_count_ceiling must be documented")
    for suite, ceiling in ceilings.items():
        if not isinstance(ceiling, int) or ceiling <= 0:
            violations.append(f"soft_test_count_ceiling[{suite!r}] must be a positive int")

    return violations


# -- invariants and quarantine -------------------------------------------------


def validate_invariants(entries: list[dict[str, Any]], root: Path = ROOT) -> list[str]:
    violations: list[str] = []
    if not entries:
        return ["invariants register is empty"]
    seen: set[str] = set()
    for entry in entries:
        invariant_id = entry.get("id")
        if not invariant_id or invariant_id in seen:
            violations.append(f"invariant id missing or duplicated: {invariant_id!r}")
        seen.add(str(invariant_id))
        if not str(entry.get("property", "")).strip():
            violations.append(f"invariant {invariant_id!r} has no property description")
        nodeid = entry.get("test")
        if not nodeid:
            violations.append(f"invariant {invariant_id!r} names no proving test")
            continue
        if not test_node_exists(str(nodeid), root):
            violations.append(f"invariant {invariant_id!r} names a missing test: {nodeid}")
            continue
        skip = test_node_skipped(str(nodeid), root)
        if skip is not None:
            violations.append(
                f"invariant {invariant_id!r} test is skipped/xfailed ({skip}): {nodeid}"
            )
    return violations


def validate_quarantine(
    entries: list[dict[str, Any]],
    *,
    root: Path = ROOT,
    today: dt.date | None = None,
    max_days: int = 90,
) -> list[str]:
    violations: list[str] = []
    today = today or dt.date.today()
    seen: set[str] = set()
    for entry in entries:
        entry_id = entry.get("id")
        if not entry_id or entry_id in seen:
            violations.append(f"quarantine id missing or duplicated: {entry_id!r}")
        seen.add(str(entry_id))
        owner = str(entry.get("owner", "")).strip()
        if not owner or owner.lower() in {"tbd", "unowned", "unassigned", "todo"}:
            violations.append(f"quarantine {entry_id!r} has no named owner")
        if not str(entry.get("reason", "")).strip():
            violations.append(f"quarantine {entry_id!r} has no reason")
        expires_raw = entry.get("expires")
        try:
            expires = dt.date.fromisoformat(str(expires_raw))
        except ValueError:
            violations.append(f"quarantine {entry_id!r} has invalid expiry date: {expires_raw!r}")
            continue
        if expires < today:
            violations.append(f"quarantine {entry_id!r} expired on {expires.isoformat()}")
        elif expires > today + dt.timedelta(days=max_days):
            violations.append(
                f"quarantine {entry_id!r} expiry {expires.isoformat()} exceeds the {max_days}-day "
                "window"
            )
        nodeid = entry.get("test")
        if nodeid and not test_node_exists(str(nodeid), root):
            violations.append(f"quarantine {entry_id!r} names a missing test: {nodeid}")
    return violations


# -- slow lane -----------------------------------------------------------------


def _marked_slow_tests(root: Path) -> set[str]:
    marked: set[str] = set()
    for base in TEST_ROOTS:
        directory = root / base
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("test_*.py")):
            tree = ast.parse(_read(path), filename=str(path))
            for name, node in _iter_test_functions(tree):
                for decorator in node.decorator_list:
                    text = ast.unparse(decorator)
                    if re.search(r"\bmark\.slow\b", text):
                        marked.add(f"{path.relative_to(root).as_posix()}::{name}")
    return marked


def validate_slow_lane(config: dict[str, Any], root: Path = ROOT) -> list[str]:
    violations: list[str] = []
    slow_lane = (config.get("ratchets") or {}).get("slow_lane") or {}
    if not slow_lane.get("nightly_job"):
        violations.append("ratchets.slow_lane.nightly_job is required")
    configured = set(slow_lane.get("nightly_tests") or [])
    marked = _marked_slow_tests(root)
    for nodeid in sorted(configured):
        if not test_node_exists(nodeid, root):
            violations.append(f"slow_lane.nightly_tests names a missing test: {nodeid}")
    for nodeid in sorted(marked - configured):
        violations.append(f"test marked slow is not listed in ratchets.slow_lane: {nodeid}")
    for nodeid in sorted(configured - marked):
        violations.append(f"slow_lane entry is not marked @pytest.mark.slow: {nodeid}")

    workflow = _yaml_workflow(root, "backend.yml")
    job_name = slow_lane.get("nightly_job")
    if job_name and job_name not in workflow.get("jobs", {}):
        violations.append(f"slow_lane.nightly_job {job_name!r} is not a job in backend.yml")
    pyproject = _read(root / "pyproject.toml")
    if "slow:" not in pyproject:
        violations.append("pyproject.toml pytest markers must register the slow marker")

    gating_paths: set[str] = set()
    e2e = workflow.get("jobs", {}).get("e2e") or {}
    for entry in ((e2e.get("strategy") or {}).get("matrix") or {}).get("include") or []:
        gating_paths.update(str(entry.get("paths", "")).split())
    for nodeid in marked:
        file_part = _node_parts(nodeid)[0]
        if file_part in gating_paths or file_part.startswith("tests/static"):
            violations.append(
                f"slow-marked test would still run in the PR gate: {nodeid} ({file_part})"
            )
    return violations


# -- contract surface map ------------------------------------------------------


def _extract_surface_items(surface_id: str, root: Path = ROOT) -> dict[str, list[str]]:
    if surface_id == "public_api_operations":
        contract = json.loads(_read(root / "contracts" / "openapi-v1.json"))
        items: dict[str, list[str]] = {}
        for path, item in contract["paths"].items():
            for method, operation in item.items():
                if method not in HTTP_METHODS:
                    continue
                operation_id = operation["operationId"]
                internal_path = "/api" + path.removeprefix("/api/v1")
                items[operation_id] = [operation_id, path, internal_path]
        return items
    if surface_id == "admin_mcp_tools":
        tools = json.loads(
            _read(root / "mcp" / "gateway-admin-mcp" / "tests" / "golden" / "tools.json")
        )
        return {name: [name] for name in tools}
    if surface_id == "client_public_exports":
        source = _read(root / "clients" / "python" / "src" / "mcp_gateway_client" / "__init__.py")
        tree = ast.parse(source)
        items = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
            ):
                assert isinstance(node.value, ast.List)
                for element in node.value.elts:
                    if isinstance(element, ast.Constant) and isinstance(element.value, str):
                        items[element.value] = [element.value]
        return items
    if surface_id == "web_api_operations":
        ids = json.loads(_read(root / "web" / "src" / "api" / "operation-ids.json"))
        return {item: [item] for item in ids}
    if surface_id == "internal_openapi":
        document = json.loads(_read(root / "web" / "src" / "api" / "openapi.json"))
        items = {}
        for path, item in document["paths"].items():
            for method, operation in item.items():
                if method not in HTTP_METHODS:
                    continue
                operation_id = operation["operationId"]
                items[operation_id] = [operation_id, path]
        return items
    return {}


def _corpus(root: Path, test_roots: Sequence[str]) -> str:
    chunks: list[str] = []
    for base in test_roots:
        directory = root / base
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".ts", ".tsx", ".js", ".mjs"}:
                chunks.append(_read(path))
    return "\n".join(chunks)


def contract_surface_violations(surface: dict[str, Any], *, root: Path = ROOT) -> list[str]:
    violations: list[str] = []
    surface_id = surface.get("id", "<missing id>")
    source = surface.get("source")
    if not source or not (root / source).exists():
        return [f"contract surface {surface_id!r} source is missing: {source}"]
    tests = list(surface.get("tests") or [])
    if not tests:
        violations.append(f"contract surface {surface_id!r} maps no tests")
    for nodeid in tests:
        if not test_node_exists(str(nodeid), root):
            violations.append(f"contract surface {surface_id!r} maps a missing test: {nodeid}")
    gate = surface.get("gate")
    if gate and not (root / gate).exists():
        violations.append(f"contract surface {surface_id!r} gate script is missing: {gate}")
    if not surface.get("require_item_mention"):
        return violations
    items = _extract_surface_items(str(surface_id), root)
    if not items:
        return [*violations, f"contract surface {surface_id!r} extracted no items"]
    roots = list(surface.get("test_roots") or ["tests"])
    corpus = _corpus(root, roots)
    overrides = surface.get("item_overrides") or {}
    for key in overrides:
        if key not in items:
            violations.append(f"contract surface {surface_id!r} has a stale override: {key}")
    for item_id, tokens in items.items():
        if any(token in corpus for token in tokens):
            continue
        override_tests = overrides.get(item_id) or []
        if override_tests:
            for nodeid in override_tests:
                if not test_node_exists(str(nodeid), root):
                    violations.append(
                        f"contract surface {surface_id!r} item {item_id!r} override test is "
                        f"missing: {nodeid}"
                    )
            continue
        violations.append(
            f"contract surface {surface_id!r} item {item_id!r} has no mapped test mention"
        )
    return violations


def validate_contract_map(config: dict[str, Any], root: Path = ROOT) -> list[str]:
    surfaces = config.get("contract_map") or []
    if not surfaces:
        return ["contract_map is empty"]
    required = {
        "public_api_operations",
        "admin_mcp_tools",
        "client_public_exports",
        "web_api_operations",
        "agent_mcp_protocol",
    }
    present = {str(surface.get("id")) for surface in surfaces}
    violations = [
        f"contract_map is missing required surface {surface_id!r}"
        for surface_id in sorted(required - present)
    ]
    for surface in surfaces:
        violations.extend(contract_surface_violations(surface, root=root))
    return violations


# -- new-test gate -------------------------------------------------------------


def _added_lines_from_diff(diff_text: str) -> dict[str, set[int]]:
    added: dict[str, set[int]] = {}
    current: str | None = None
    new_line = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current = line.removeprefix("+++ b/")
            added.setdefault(current, set())
            continue
        if line.startswith("+++ "):
            current = None
            continue
        if line.startswith("@@") and current is not None:
            match = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if match:
                new_line = int(match.group(1))
            continue
        if current is None or line.startswith("---"):
            continue
        if line.startswith("+"):
            added[current].add(new_line)
            new_line += 1
        elif not line.startswith("-"):
            new_line += 1
    return added


def _is_tautology(node: ast.Assert) -> bool:
    test = node.test
    if isinstance(test, ast.Constant):
        return True
    if isinstance(test, ast.Compare) and len(test.comparators) == 1:
        left, right = test.left, test.comparators[0]
        return ast.dump(left) == ast.dump(right)
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.comparators[0], ast.Constant)
        and isinstance(test.left, ast.Constant)
    ):
        return ast.literal_eval(test.left) == test.comparators[0].value
    return False


def _has_observable_assertion(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Assert) and not _is_tautology(child):
            return True
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Attribute) and func.attr in {"raises", "warns", "fail"}:
                return True
            if isinstance(func, ast.Attribute) and func.attr in {"assert_true", "assertEqual"}:
                return True
    return False


def _has_tautology(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(child, ast.Assert) and _is_tautology(child) for child in ast.walk(node))


def validate_added_test_functions(source: str, added_lines: set[int], label: str) -> list[str]:
    violations: list[str] = []
    if not added_lines:
        return violations
    tree = ast.parse(source, filename=label)
    for name, node in _iter_test_functions(tree):
        start = node.lineno
        end = node.end_lineno or start
        if not any(start <= line <= end for line in added_lines):
            continue
        docstring = ast.get_docstring(node) or ""
        if len(docstring.split()) < 3:
            violations.append(f"{label}::{name} has no behaviour/failure docstring")
        elif not _FAILURE_DOCSTRING.search(docstring):
            violations.append(f"{label}::{name} docstring must name the failure mode it protects")
        if _has_tautology(node):
            violations.append(f"{label}::{name} contains a tautological assertion")
        if not _has_observable_assertion(node):
            violations.append(
                f"{label}::{name} has no observable assertion (mock-call-only or assertion-free)"
            )
    return violations


def _resolve_base(base: str | None, root: Path) -> str | None:
    refs = [base] if base else []
    env_base = os.environ.get("SUITE_HEALTH_BASE")
    if env_base:
        refs.append(env_base)
    refs.append("origin/main")
    for ref in refs:
        completed = subprocess.run(
            ["git", "merge-base", ref, "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            return completed.stdout.strip()
    return None


def validate_new_tests(base: str | None = None, root: Path = ROOT) -> list[str]:
    resolved = _resolve_base(base, root)
    if resolved is None:
        return [
            "cannot resolve the new-test gate base ref; fetch origin/main or pass "
            "--new-test-base <ref>"
        ]
    paths = ["tests", "clients/python/tests", "mcp/gateway-admin-mcp/tests"]
    changed = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=AM", resolved, "--", *paths],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if changed.returncode != 0:
        return [f"new-test gate git diff failed: {changed.stderr.strip()}"]
    test_files = [
        line.strip()
        for line in changed.stdout.splitlines()
        if line.strip().endswith(".py") and Path(line.strip()).name.startswith("test_")
    ]
    if not test_files:
        return []
    diff = subprocess.run(
        ["git", "diff", "--unified=0", resolved, "--", *test_files],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        return [f"new-test gate git diff failed: {diff.stderr.strip()}"]
    added_by_file = _added_lines_from_diff(diff.stdout)
    violations: list[str] = []
    for relative in test_files:
        path = root / relative
        if not path.is_file():
            continue
        violations.extend(
            validate_added_test_functions(_read(path), added_by_file.get(relative, set()), relative)
        )
    return violations


# -- diff coverage -------------------------------------------------------------


def compute_diff_coverage(
    changed_lines: dict[str, set[int]], coverage: dict[str, Any]
) -> tuple[float, dict[str, tuple[int, int]]]:
    """Return overall diff coverage and per-file (covered, executable) counts."""
    files = coverage.get("files") or {}
    total_covered = 0
    total_executable = 0
    per_file: dict[str, tuple[int, int]] = {}
    for path, lines in changed_lines.items():
        info = files.get(path)
        if info is None:
            per_file[path] = (0, len(lines))
            total_executable += len(lines)
            continue
        executed = set(info.get("executed_lines") or [])
        missing = set(info.get("missing_lines") or [])
        executable = {line for line in lines if line in executed or line in missing}
        covered = executable & executed
        per_file[path] = (len(covered), len(executable))
        total_covered += len(covered)
        total_executable += len(executable)
    percent = 100.0 if total_executable == 0 else total_covered / total_executable * 100
    return percent, per_file


def diff_coverage_violations(
    base: str, coverage_path: Path, *, root: Path = ROOT, threshold: int | None = None
) -> list[str]:
    config = load_config(root)
    diff_config = config["ratchets"]["diff_coverage"]
    threshold = int(diff_config["percent"]) if threshold is None else threshold
    include = list(diff_config["include"])
    completed = subprocess.run(
        ["git", "diff", "--unified=0", base, "--", *include],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        return [f"diff coverage git diff failed: {completed.stderr.strip()}"]
    changed = _added_lines_from_diff(completed.stdout)
    changed = {path: lines for path, lines in changed.items() if path.endswith(".py") and lines}
    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    percent, per_file = compute_diff_coverage(changed, coverage)
    violations: list[str] = []
    if percent < threshold:
        violations.append(f"diff coverage {percent:.1f}% is below the {threshold}% ratchet")
    for path, (covered, executable) in sorted(per_file.items()):
        if executable and covered / executable * 100 < threshold:
            violations.append(
                f"diff coverage for {path}: {covered}/{executable} changed executable lines "
                f"({covered / executable * 100:.1f}%) below {threshold}%"
            )
    return violations


# -- test count soft ceiling ---------------------------------------------------


def test_count_report(root: Path = ROOT, config: dict[str, Any] | None = None) -> list[str]:
    config = config or load_config(root)
    ceilings = ((config.get("ratchets") or {}).get("soft_test_count_ceiling")) or {}
    counts: dict[str, int] = {}
    for suite, base in (
        ("tests/static", "tests/static"),
        ("tests/e2e", "tests/e2e"),
        ("clients/python", "clients/python/tests"),
        ("mcp/gateway-admin-mcp", "mcp/gateway-admin-mcp/tests"),
    ):
        total = 0
        directory = root / base
        if directory.exists():
            for path in sorted(directory.rglob("test_*.py")):
                tree = ast.parse(_read(path), filename=str(path))
                total += sum(1 for _ in _iter_test_functions(tree))
        counts[suite] = total
    web_total = 0
    web_tests = root / "web" / "src"
    if web_tests.exists():
        pattern = re.compile(r"\b(?:it|test)\s*\(")
        for path in sorted(web_tests.rglob("*.test.*")):
            web_total += len(pattern.findall(_read(path)))
    counts["web"] = web_total
    report: list[str] = []
    for suite, count in counts.items():
        ceiling = ceilings.get(suite)
        suffix = f" (soft ceiling {ceiling})" if ceiling is not None else " (no ceiling recorded)"
        status = "OVER" if ceiling is not None and count > ceiling else "ok"
        report.append(f"{suite}: {count} tests{suffix} [{status}]")
    return report


# -- aggregate check -----------------------------------------------------------


def check_all(
    base: str | None = None,
    *,
    root: Path = ROOT,
    today: dt.date | None = None,
) -> list[str]:
    violations = check_policy_document(root)
    try:
        config = load_config(root)
    except (OSError, json.JSONDecodeError) as error:
        return [*violations, f"cannot load {CONFIG_PATH}: {error}"]
    violations.extend(validate_config(config, root=root))
    violations.extend(validate_invariants(config.get("invariants") or [], root=root))
    max_days = int(
        ((config.get("ratchets") or {}).get("flake_budget") or {}).get("quarantine_max_days") or 90
    )
    violations.extend(
        validate_quarantine(
            config.get("quarantine") or [], root=root, today=today, max_days=max_days
        )
    )
    violations.extend(validate_slow_lane(config, root=root))
    violations.extend(validate_contract_map(config, root=root))
    violations.extend(validate_new_tests(base, root=root))
    return violations


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="run every suite-health ratchet")
    parser.add_argument(
        "--new-test-base",
        metavar="REF",
        help="base ref (or SHA) for the new-test justification gate",
    )
    parser.add_argument(
        "--diff-coverage",
        nargs=2,
        metavar=("BASE", "COVERAGE_JSON"),
        help="check changed-line coverage from a coverage.py JSON report",
    )
    args = parser.parse_args(argv)

    if args.diff_coverage:
        base, coverage_path = args.diff_coverage
        violations = diff_coverage_violations(base, Path(coverage_path))
        if violations:
            print("diff coverage failed:", file=sys.stderr)
            for message in violations:
                print(f"  - {message}", file=sys.stderr)
            return 1
        print("diff coverage passed")
        return 0
    if args.new_test_base:
        violations = validate_new_tests(args.new_test_base)
        if violations:
            print("new-test gate failed:", file=sys.stderr)
            for message in violations:
                print(f"  - {message}", file=sys.stderr)
            return 1
        print("new-test gate passed")
        return 0
    if not args.check:
        parser.error("choose --check, --new-test-base REF or --diff-coverage BASE JSON")

    violations = check_all(args.new_test_base)
    config = load_config()
    print("suite-health counts (soft observation only):")
    for line in test_count_report(config=config):
        print(f"  {line}")
    if violations:
        print("suite-health checks failed:", file=sys.stderr)
        for message in violations:
            print(f"  - {message}", file=sys.stderr)
        return 1
    print("suite-health checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
