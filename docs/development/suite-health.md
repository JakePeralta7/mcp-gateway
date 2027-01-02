# Suite health baseline and ratchets

This document records mcp-gateway's test-suite right-sizing baseline and
ratchets under the ecosystem policy in hub ADR 0023
(`0023-test-suite-right-sizing`, the master hub's
`docs/decisions/0023-test-suite-right-sizing.md`; ecosystem ADRs live in the
master hub, not in this repository). It follows the existing architecture gates
and does **not** weaken any of them:

- public API allowlist, operation-ID ratchet and OpenAPI snapshot checks
  (`tests/static/test_public_api_contract.py`, `scripts/export_public_api.py`,
  `scripts/check_architecture.py --api`);
- exact pins and adoption gates (`test_quoin_*_adoption.py`, `test_quoin_pins.py`,
  dependency cap comments in `pyproject.toml`);
- CI parity and integrity (`tests/static/test_ci_parity.py`,
  `tests/static/test_ci_integrity.py`, `tools/verify.py`);
- version trains and release checks (`test_version_trains.py`,
  `tools/bump_version.py check`);
- the MCP golden contract, reviewed golden JSON and SDK-bump alarm
  (`tests/static/test_fastmcp_contract.py`,
  `mcp/gateway-admin-mcp/tests/golden/*.json`,
  `mcp/gateway-admin-mcp/tests/test_golden_parity.py`);
- the real-Postgres migration job and real-PG backup/restore round-trip.

Machine-readable thresholds, floors, registers and the contract-surface map
live in [`docs/development/suite-health.json`](suite-health.json).
`scripts/check_suite_health.py --check` validates the service-free ratchets and
is called by `tests/static/test_suite_health.py`, so those checks run in CI and
`tools/verify.py`. The static runtime budget is also enforced by a
`pytest_sessionfinish` hook in `tests/conftest.py`. Mutation floors are a
periodic-review ratchet (the configured floors and recorded baseline are
checked, but the mutant run is not per-PR), and **diff coverage is a staged
local gate not yet wired into CI or `tools/verify.py`** (see
[Diff coverage](#diff-coverage)); the docs do not claim CI enforcement for it
yet.

## Baseline (fixed commit)

Recorded on 2027-01-02 against base `main` commit `7e94665`. The baseline host
was a shared Linux machine running several unrelated test suites concurrently;
wall-clock numbers are therefore an upper bound (CPU user time is shown where
measured) and the two subprocess-timeout failures in the static run are
environmental contention, not repository flakes. Re-run the commands below on
a quiet CI runner to refresh the numbers before changing a budget.

| Layer | Command | Suite size | Runtime / budget |
| --- | --- | --- | --- |
| `tests/static` | `uv run pytest tests/static -q --durations=25` | 2140 collected (1568 test functions) | 573.15s pytest-reported, 594.5s outer wall, 160.29s user under contention; **runtime budget 900s** |
| `tests/e2e` PR gate | `uv run pytest -q <gating suites>` (CI `e2e` matrix: auth, security, rbac, hitl, ha, audit, catalog) | 284 test functions overall | CI `timeout-minutes: 40` per suite |
| `tests/e2e` nightly | `uv run pytest tests/e2e -q --ignore=tests/e2e/test_backup.py` | remaining e2e tree | CI `e2e-full`, `timeout-minutes: 120`, schedule 03:17 UTC + manual |
| `clients/python` | `cd clients/python && uv run pytest -q` | 158 test functions | CI `python-client` job, 20 minute timeout |
| `mcp/gateway-admin-mcp` | `cd mcp/gateway-admin-mcp && uv run pytest -q` | 119 test functions | CI `gateway-admin-mcp` job, 20 minute timeout |
| `web` | `cd web && pnpm test` | 572 test/`it` cases | CI `frontend` job, 20 minute timeout; pnpm/node unavailable on the baseline host |

The static job timeout is 20 minutes; the 900s runtime budget leaves room for
`uv sync`, Ruff, mypy, architecture checks and job overhead. The budget is
validated against both the recorded baseline and the workflow timeout by
`scripts/check_suite_health.py`.

### Slowest static tests at baseline

Measured with `uv run pytest tests/static -q --durations=25` on the contended
host (full log in the task evidence; the slowest tests are subprocess-based
import/boundary checks, not sleeps):

| Test | Seconds |
| --- | --- |
| `tests/static/test_quoin_devtools_adoption.py::test_e2e_live_database_name_guard_rejects_non_disposable_names` | 148.32 |
| `tests/static/test_tool_namespace_sites.py::test_namespace_encoding_sites_are_frozen` | 74.17 |
| `tests/static/test_import_smoke.py::test_import_main_without_reachable_database` | 30.87 |
| `tests/static/test_quoin_devtools_adoption.py::test_e2e_conftest_guard_requires_exact_override_acknowledgement` | 26.69 |
| `tests/static/test_quoin_devtools_adoption.py::test_e2e_conftest_guard_normalizes_and_accepts_disposable_urls[...]` | 20.07 (next three: 17.05, 14.90, 10.79) |
| `tests/static/test_skill_source_unit.py::test_fetch_snapshot_from_local_repo_and_pin` | 18.00 |
| `tests/static/test_db_import_boundary.py::test_db_models_import_is_service_free_and_config_free` | 10.08 |

The subprocess-based tests carry their own hard timeouts in source (for
example the import smoke test's 60s subprocess timeout and 20s wall sanity
bound); on a quiet runner they complete in a few seconds. Because these three
over-30s entries were contention-inflated, they are listed as explicit
`slow_lane.baseline_exemptions` in the JSON register (not marked `slow`) with
a refresh rule: re-run `uv run pytest tests/static -q --durations=25` on a quiet
CI runner when refreshing the baseline; any test still over the 30s threshold
then either moves to the nightly lane with `@pytest.mark.slow` or keeps a
documented exemption with a fresh reason. The external-image Playwright MCP
upstream test (`tests/e2e/test_playwright_mcp.py`) is marked `slow` and listed
in `nightly_tests` (nightly `e2e-full` lane); the static suite and the PR e2e
matrix carry no slow-marked tests.

### Flake history

- Repository history contains no open quarantine entries and no
  `pytest.mark.skip`/`xfail` markers in `tests/static` or `tests/e2e`
  (`grep` over the tree); one historical flake fix appears in git history
  (`b0436a5`, merge of `task/fix-modern-era-flake`).
- The last 20-30 hosted CI runs were not queryable from the baseline host;
  the operational rule is to read the Actions history when refreshing this
  baseline and record any rerun/flaky test in the quarantine register.
- The baseline static run had two `subprocess.TimeoutExpired` failures under
  concurrent shared-host load (`test_import_smoke.py::...` and
  `test_quoin_devtools_adoption.py::test_e2e_live_database_name_guard_rejects_non_disposable_names`);
  both tests assert real bootstrap/guard behaviour and are kept under the
  keep list, not quarantined or deleted.

### Coverage and mutation on critical modules

Measured on the baseline commit with:

```bash
uv run --with coverage python -m coverage run --branch \
  --data-file=/tmp/opencode/mcp5-coverage -m pytest \
  tests/static/test_mcp_filtering.py \
  tests/static/test_tool_inventory.py \
  tests/static/test_api_tokens.py \
  tests/static/test_api_token_auth.py \
  tests/static/test_api_token_limits.py \
  tests/static/test_security_unit.py \
  tests/static/test_public_api_contract.py -q
uv run --with coverage python -m coverage report \
  --data-file=/tmp/opencode/mcp5-coverage --precision=1 \
  --include='app/mcps/filtering.py,app/mcps/tool_inventory.py,app/auth/api_tokens.py,app/security/ssrf.py,app/api/public_contract.py'
```

Coverage at baseline (statement + branch, 130 targeted tests in 16.2s;
`app/mcps/tool_inventory.py` 90.1% and `app/auth/api_tokens.py` 84.8% were
measured as additional spot checks alongside the three critical mutation
modules):

| Critical module | Coverage | Mutation (killed / evaluated) | Floor |
| --- | --- | --- | --- |
| `app/mcps/filtering.py` | 100.0% | 70.3% (102/145) | 65% |
| `app/security/ssrf.py` | 55.0% | 56.2% (18/32; 58 no-tests mutants excluded) | 50% |
| `app/api/public_contract.py` | 100.0% | 60.0% (27/45) | 55% |

Mutation measurement uses the pinned configuration in `pyproject.toml`
(`[tool.mutmut]`, `only_mutate` + the fast target test selection, with the
`also_copy` inputs the tests read) and the exact-pinned target suite:

```bash
uv run --with mutmut mutmut run --max-children 4
uv run --with mutmut mutmut results --all true
uv run --with mutmut mutmut export-cicd-stats
```

The baseline run produced 280 mutants: 147 killed, 75 survived and 58
`no tests` (all 58 in the SSRF `resolve_webhook_host` paths not exercised by
the selected static tests, excluded from the score denominator;
`mutants/mutmut-cicd-stats.json` recorded `killed: 147, survived: 75,
no_tests: 58, suspicious: 0, timeout: 0`). Logged timing evidence records
89.9s mutant generation (`done in 89862ms` in the mutation log) and 65.0s
mutant execution derived from the logged 4.31 mutations/second over 280
mutants; stats collection was not separately timed in the preserved evidence,
so the supported phase sum is 154.9s (excluding untimed stats collection and
process startup overhead). Mutation is a
periodic-review
ratchet (not a per-PR gate because a full mutant run is expensive);
`tests/static/test_suite_health.py` enforces that 3-5 critical modules are
recorded, each map to existing tests, each has a floor, and recorded mutation
does not fall below its floor. The measured per-module values are stored in
`critical_modules[]` in the JSON register and must be refreshed (with
evidence) whenever a floor changes.

## Ratchets

Thresholds are set from this baseline and recorded in
[`docs/development/suite-health.json`](suite-health.json); CI and
`tools/verify.py` enforce the service-free checks through
`tests/static/test_suite_health.py` (runtime hook in `tests/conftest.py`).
Diff coverage is a staged local gate, not a CI/verify step yet.

- **Runtime budget:** the PR static suite (`tests/static`) must finish within
  900 seconds (baseline 573s under contention). The hook in
  `tests/conftest.py` fails a green static run that exceeds the budget and
  prints elapsed vs budget; a run that is already red keeps its failure. The
  e2e PR gating matrix keeps its per-job 40-minute timeout; the nightly
  `e2e-full` lane has a 120-minute timeout.
- **Slow lane:** tests that take longer than 30 seconds (on a quiet runner),
  whose cost belongs to the nightly schedule, or that depend on external-internet/
  upstream images (such as `tests/e2e/test_playwright_mcp.py`, which needs the
  movable `mcp/playwright:latest` upstream browser image; owner `gateway-team`)
  are marked `@pytest.mark.slow` and listed in
  `ratchets.slow_lane.nightly_tests` with the `e2e-full` nightly job.
  The checker fails if a slow-marked test is still in the PR gate (static suite
  or e2e gating matrix) or if a marked test is missing from `nightly_tests`.
  Contention-inflated baseline entries stay in
  `ratchets.slow_lane.baseline_exemptions` with a reason until a quiet-runner
  refresh reclassifies them; the checker validates every exemption names a real
  unmarked test with a reason.
- **Flake budget:** zero new flaky tests. Any quarantine entry in the
  `quarantine` register must name a real test, an owner (no `tbd`/`unassigned`),
  a reason and an ISO expiry date no more than 90 days ahead. Expired entries
  fail `scripts/check_suite_health.py --check`. High-risk tests are fixed or
  quarantined with an owner/expiry, never silently deleted (ADR 0023 keep list).
- **Diff coverage (staged, not yet wired into CI/verify):** at least 80% of
  changed executable lines under `app/`, `clients/python/src/`,
  `mcp/gateway-admin-mcp/src/` and `web/src/` must be covered by the matching
  layer tests. This ratchet currently lands as a local gate with a reproducible
  command; per-layer coverage collection/merge across the backend static/e2e
  and frontend jobs is follow-up work. Run it with a coverage JSON report
  (`coverage.py --json` shape: `{"files": {...}}`):

  ```bash
  uv run python scripts/check_suite_health.py --diff-coverage origin/main coverage.json
  ```

  The command fails closed: every changed included file, including non-Python
  files under `web/src/`, must be present in the coverage input (or be covered
  by an equivalent report entry); missing coverage files or entries count as
  uncovered and fail the threshold. There is deliberately no `.py`-only filter,
  so web changes cannot pass unmeasured.
- **Mutation-score floor:** 65% on `app/mcps/filtering.py`, 50% on
  `app/security/ssrf.py` and 55% on `app/api/public_contract.py`, reviewed
  periodically with `mutmut` and enforced against the recorded baseline in the
  JSON register.
- **Invariants register:** the `invariants` list records properties that must
  never break — tenant isolation, authorization matrix, tool-call policy order,
  public token boundary, bearer-only public contract, HITL single-use and
  expiry, multi-replica leases, audit spool idempotency and poison durability,
  migration/backup data preservation, retention caps, audit redaction and SSRF
  guard — each with one named proving test at the cheapest layer. The checker
  verifies every named test exists and is not skipped/xfailed.

## Contract-surface map

`contract_map` in the JSON register compares each public surface with its test
inventory so new routes and tools cannot ship untested:

| Surface | Source of truth | Mapping |
| --- | --- | --- |
| Public API (57 operations) | `contracts/openapi-v1.json` | every operation ID/path must appear in a test across `tests/`, the Python client tests, the admin MCP tests or `web/src`; the transfer operation is explicitly mapped to `tests/e2e/test_user_group_workspaces.py::test_transfer_ownership`; completeness tests pin the allowlist, operation IDs, client registry and admin MCP coverage |
| Admin MCP tools (56 tools) | `mcp/gateway-admin-mcp/tests/golden/tools.json` | every tool name must appear in the admin MCP test tree; contract, golden-snapshot and server-surface tests pin completeness |
| Python client public exports | `clients/python/src/mcp_gateway_client/__init__.py` | every literal `__all__` export must appear in client tests, with explicit export-resolution overrides for the seven plugin/result/retry names not named directly; export-resolution and duplicate checks pin completeness |
| Python client generated models | `clients/python/src/mcp_gateway_client/models/__init__.py` | `test_every_export_resolves`, `test_the_committed_models_are_current`, `test_every_registered_operation_is_typed` and the codegen gate |
| Web admin API surface | `web/src/api/operation-ids.json` | `web/src/api/paths.test.ts`, `web/src/architecture.test.ts` and `web/scripts/check-api.mjs` (`pnpm check:api`) |
| Internal OpenAPI snapshot | `web/src/api/openapi.json` | architecture `--api` stale-snapshot probe and public-contract freshness test |
| Agent MCP protocol | `app/proxy/gateway_server.py` | e2e endpoint tests plus `test_fastmcp_contract.py` and `test_tools_list.py` |
| Browser critical journeys | `web/e2e/journeys.json` | every journey id must appear in `web/e2e/critical-journeys.spec.ts` and every listed operation id must exist in `web/src/api/operation-ids.json`; the visible `browser-e2e` workflow runs them against the built SPA and real gateway |

The checker fails when a surface source gains an item with no mapped test
mention (or when a mapped test/override disappears), and reports stale
overrides. New routes, tools, exports or operation IDs therefore need a test
entry in the map in the same change.

## New-test gate

Every new or modified test function added since the base ref must state the
behaviour it protects and the failure mode it guards, and it must assert an
observable outcome (not `assert True`, an inline tautology, or mock-call-only
assertions). Run it directly with:

```bash
uv run python scripts/check_suite_health.py --new-test-base origin/main
```

`scripts/check_suite_health.py --check` (run by `tests/static`) performs the
same check against the resolved merge-base (`SUITE_HEALTH_BASE` overrides the
base ref). Tests added for this gate exercise the red paths with synthetic
sources. Snapshot-only and mock-call-only tests are rejected in review as well
as by this gate; existing tests that are already valuable stay untouched under
the ADR 0023 keep list and small-batches rule.

## Soft test-count ceiling

`soft_test_count_ceiling` in the JSON register is **observed only** and never
used as a KPI: `scripts/check_suite_health.py --check` prints current test
counts and whether each suite is under its ceiling, but only the ratchets above
fail the check. Current ceilings are static 1700, e2e 320, client 190, admin
MCP 150 and web 700.

## Reproducing the checks

```bash
# Full service-free suite-health validation (also runs in tests/static + CI)
uv run python scripts/check_suite_health.py --check

# New-test justification gate against a base commit
uv run python scripts/check_suite_health.py --new-test-base origin/main

# Changed-line coverage gate from a coverage.py JSON report
uv run python scripts/check_suite_health.py --diff-coverage origin/main coverage.json

# Baseline suite runtimes and slowest tests
uv run pytest tests/static -q --durations=25
uv run pytest tests/e2e/test_migrations.py -q   # needs GATEWAY_TEST_DATABASE_URL or Docker

# Browser E2E critical journeys (CI job: .github/workflows/browser-e2e.yml)
cd web && pnpm exec playwright test
```
