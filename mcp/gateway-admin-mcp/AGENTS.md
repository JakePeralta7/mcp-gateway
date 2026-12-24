# AGENTS.md

Guidance for AI agents working on the mcp-gateway admin MCP.

## Commands

- Install: `uv sync --group dev` (Python >= 3.14; creates `.venv`).
- Edit loop: `uv run ruff check . && uv run ruff format --check . && uv run mypy src`.
- Commit gate: the above plus `uv run pytest -q`.
- Run: `uv run python -m gateway_admin_mcp` with `MCP_GATEWAY_URL` and
  `MCP_GATEWAY_API_TOKEN`. Logs go to stderr; stdout is MCP stdio only.
- Integration (opt-in): seed a live gateway with
  `uv run python evals/seed.py`, then
  `MCP_GATEWAY_INTEGRATION=1 uv run pytest -q -m integration`.
- Image (from the repository root, context must include `clients/python`):
  `docker build -f docker/gateway-admin-mcp.Dockerfile -t mcp-gateway-admin-mcp:dev .`
- The dev shell is Windows PowerShell; prefer temp `.py` files over inline
  `python -c "..."` to avoid quoting problems.

## Layout

- `src/gateway_admin_mcp/runtime.py` - the single `MCPServer`, the injected
  client protocol, the `ContextVar` correlation id, tool annotations, the
  read-only/write-scope gates, `GatewayAdminMcpError`, error mapping and
  redaction. Helpers import it; it imports no helpers.
- `src/gateway_admin_mcp/server.py` - `load_settings(env)` -> frozen
  `Settings` -> `create_client` -> stderr logging -> `register_helpers` ->
  `mcp.run(transport="stdio")`. The token is a `SecretStr` with
  `field(repr=False)`.
- `src/gateway_admin_mcp/allowlist.py` - the curated tool table
  (`ToolSpec`), forbidden path families, `read_tool`/`write_tool`
  registration helpers. This is the security boundary of the MCP.
- `src/gateway_admin_mcp/plugins.py` - `ReadOnlyGuard`, the client-seam half
  of the read-only gate (validated with
  `PluginChain.build(required={"read_only_guard"})`).
- `src/gateway_admin_mcp/helpers/` - one module per domain plus
  `_shared.py` (`call`, `one`, `paged`, `write`, `deleted`). Importing the
  package registers read tools; `register_writes()` is the write entry point.
- `tests/golden/tools.json` / `error_codes.json` - deterministic parity
  snapshots.

## Rules

- Writes register only from `helpers.register_writes()`, called by
  `server.register_helpers` after settings load and only when
  `MCP_GATEWAY_READ_ONLY=false` **and** `MCP_GATEWAY_TOKEN_WRITE_SCOPE=true`.
  Never register a write tool at module import time, and never copy the
  read-only flag into a helper module.
- Every tool comes from `allowlist.TOOL_SPECS` and wraps exactly one public
  operation of `contracts/openapi-v1.json`. Never invent an endpoint or add a tool
  outside the table.
- Never expose token management, auth lifecycle, config/settings/secrets,
  user administration, approvals, ad-hoc audit SQL, MCP catalog
  administration, credential minting, or MCP/agent/group/skill mutations.
- Every tool carries annotations; destructive tools take
  `confirm: bool = False` and call `runtime.require_confirm`.
- Every tool goes through `@runtime.gateway_errors`; coded errors preserve the
  problem envelope after redaction.
- Never log the API token, the Authorization header or a request body.
  `runtime._safe_args` hides sensitive names; add a name to
  `runtime._SENSITIVE_KEY` if you introduce one.
- Do not import `app` (the server app) or read database/bootstrap
  environment: this is an external client-only adapter.

## Add a tool (recipe)

1. Add one `ToolSpec` to `allowlist.TOOL_SPECS` (read or write, destructive or
   not). It must map to an existing public operation.
2. Add the helper to the right domain module: `_shared.one`/`paged` for reads,
   `_shared.write`/`deleted` for mutations.
3. Reads use `@read_tool("<name>")` at module level; writes are plain
   `@runtime.gateway_errors` functions listed in that module's
   `register_writes()`.
4. Destructive writes take `confirm: Confirm = False` and call
   `runtime.require_confirm`.
5. Add a domain test, update the README tool table, then
   `uv run python tests/test_golden_parity.py` and `uv run pytest -q`.

## Testing rules

- No network in unit tests. `tests/fakes.py` provides `FakeClient`,
  `result` and `make_settings`; `tests/conftest.py` resets runtime state
  after every test.
- Read-only absence is asserted in subprocesses (`tests/test_server_surface.py`):
  write registration is process-wide and irreversible.
- `tests/test_integration.py` is explicitly opt-in
  (`MCP_GATEWAY_INTEGRATION=1`) and discovers seeded rows by name prefix.

## Docs index

| Doc | Trust | Consult when |
| --- | --- | --- |
| `README.md` | Live | Configuring and running the server, tool table, exclusions |
| `.env.example` | Live | Adding or renaming an environment variable |
| `pyproject.toml` | Live | Dependencies, scripts, Python floor |
| `AGENTS.md` | Live | Commands, layout, conventions |

Code and this file win over prose docs; if a convention changes, change both.
