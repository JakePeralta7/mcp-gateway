# AGENTS.md

Guidance for AI agents working on `mcp-gateway-client` (`clients/python`).

## This is an independent uv project

`clients/python` has its own `pyproject.toml`, `uv.lock` and `.venv`. It is
**not** a uv workspace member: do not add `[tool.uv.workspace]` anywhere, and
run uv commands from this directory.

## Commands

- Install: `uv sync --group dev` (Python >= 3.14).
- Lock: `uv lock` (commit `uv.lock`).
- Lint/format: `uv run ruff check .` and `uv run ruff format --check .`.
- Types: `uv run mypy src`.
- Layering: `uv run lint-imports` (contracts live in `[tool.importlinter]`).
- Registry: `uv run python -m mcp_gateway_client.registry --check` prints the
  operation table and validates it.
- Public contract: `uv run python scripts/check_openapi_contract.py`
  cross-checks the registry against `../../contracts/openapi-v1.json` (exact
  coverage in both directions, bearer-only, path parameters, generated model
  identity, required-field subsets, scope/method consistency).
- Tests: `uv run pytest -q` (no network, no real sleeps).
- Regenerate wire models: `uv run python scripts/generate_models.py`; commit
  the result and keep
  `git diff --exit-code -- src/mcp_gateway_client/models/_generated.py` clean.
- Build: `uv build --no-sources` and `uv run python scripts/check_wheel.py`.

## Layout

- `src/mcp_gateway_client/models/` -- generated wire models only
  (`_generated.py` comes from `../../contracts/openapi-v1.json`; never hand-edit it).
  `resources.py` re-exports the models the registry and resources use.
- `src/mcp_gateway_client/errors.py` -- the error hierarchy and the single
  envelope parser.
- `src/mcp_gateway_client/transport.py` -- protocols, httpx implementations,
  bounded timeouts, base-URL normalization and credential-redacting reprs.
- `src/mcp_gateway_client/retry.py` -- retry classification and backoff policy.
- `src/mcp_gateway_client/pagination.py` -- `Page[T]` and capped iteration.
- `src/mcp_gateway_client/registry.py` -- `Operation`, `OperationRegistry`,
  scope enums, validation and the `--check` CLI.
- `src/mcp_gateway_client/operations.py` -- the default operation table as data.
- `src/mcp_gateway_client/executor.py` -- operation resolution, plugin pipeline,
  retry owner, circuit breaker, typed `OperationResult`/error mapping.
- `src/mcp_gateway_client/plugins/` -- `base.py` (protocol, contexts, ordered
  chain) and `builtin/` (auth, correlation, redaction, telemetry, url_guard).
- `src/mcp_gateway_client/resources/` -- typed methods that only call
  `executor.execute(operation_id, ...)`; each class declares `operation_ids`.
- `src/mcp_gateway_client/client.py` -- `McpGatewayClient` /
  `AsyncMcpGatewayClient`.
- `src/mcp_gateway_client/testing.py` -- fake transports for consumers' tests.
- `scripts/generate_models.py` -- reads `../../contracts/openapi-v1.json`, writes
  `models/_generated.py`, `--check` for freshness; generic codegen/freshness
  mechanics come from `quoin_devtools.client`, while the contract path,
  generator options and model policy stay client-owned.
- `scripts/check_openapi_contract.py` -- registry vs public contract coverage;
  generic report/schema/path-parameter/model-check helpers come from
  `quoin_devtools.client`, while the registry, exclusion/security/scope
  policies and report shape stay client-owned.
- `scripts/check_wheel.py` -- wheel shape and metadata gate; generic
  wheel/sdist inspection comes from `quoin_devtools.client` with the client's
  required entries, dependencies and sdist exclusions.

Layering (enforced by import-linter): models at the bottom, then errors,
transport, registry/plugins/pagination, executor, resources, client. `models`
never imports the rest of the package; `plugins` never imports `transport`.

## Conventions

- Never import the mcp-gateway server (`app`) or any other app module:
  the client talks to a URL, never to in-process server code.
- No network and no sleeps in unit tests; use `tests/fakes.py`-style scripted
  transports and `mcp_gateway_client.testing`.
- Runtime generic primitives (transport/httpx security defaults, retry
  constants, redaction primitives, testing doubles) come from the exact-pinned
  PyPI dependency `quoin-client==0.1.0`; keep host-owned models, operations,
  resources, facade, error taxonomy/messages, codegen/contract/wheel scripts,
  CLI/`--check` and public API. Map quoin `ResponseTooLargeError`/
  `ConfigurationError` into the client's taxonomy (non-retryable protocol /
  configuration) in both sync and async paths.
- TLS verification is always on and redirects are always off; do not add a
  switch for either.
- The token is a `SecretStr`: never interpolate it into a message, log, repr
  or error; use the redaction plugin and the redacting request repr.
- Keep the one-version-source rule: `version` lives in `pyproject.toml`, and
  `mcp_gateway_client.__version__` reads the installed metadata.

## Releasing

Releases are tag-gated (`mcp-gateway-client-v<version>`) and published to
PyPI with Trusted Publishing after the `pypi-mcp-gateway-client` environment is
approved; there is no API token anywhere. The workflow is
`.github/workflows/publish-mcp-gateway-client.yml`: it gates on the tag/version
match, runs the client's full check suite, rebuilds the wheel from the tag
(`uv build --no-sources`), checks the wheel contents, uploads the artifact, and
publishes it from an environment-protected job that never checks out source.
The tag must match `pyproject.toml`'s `version`. SemVer: the client major
tracks the API path major, minor adds operations, patch fixes. Never delete a
release -- yank it and publish a patch (PEP 592). The changelog entry ships in
the same change as the code.
