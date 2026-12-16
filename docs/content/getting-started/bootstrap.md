---
title: "Bootstrap & first-run setup"
section: "Getting started"
order: 2
---

# Bootstrap and first-run setup

All runtime configuration lives in Postgres and is edited in the admin UI. The
only out-of-band bootstrap inputs are two environment variables; there is no
bootstrap file:

| Variable | Required | Purpose |
| --- | --- | --- |
| `MCP_GATEWAY_DATABASE_URL` | yes | PostgreSQL DSN including the database password (`postgresql+asyncpg://<user>:<password>@<host>:<port>/<database>`) |
| `MCP_GATEWAY_MASTER_KEY` | yes | Base64-encoded 32-byte master key encrypting stored secrets |

The gateway validates both at startup and fails fast with names-only errors
(missing/invalid variable names, never the DSN, password, or key value). The
DSN must use a PostgreSQL scheme and include a host, database name, and
password. Master keys must be valid base64 that decodes to exactly 32 bytes;
placeholder values are rejected. There is no default master key and no default
database password.

## Generate the master key

```bash
uv run python -m mcp_gateway.bootstrap --generate
```

The command prints a ready-to-export assignment:

```bash
MCP_GATEWAY_MASTER_KEY=<generated base64 32-byte key>
```

Store the output safely (for example in a secrets manager or a host `.env`
file excluded from version control). A lost key makes existing secrets
unreadable.

## Rotate the master key

Key rotation reads both keys from environment variables — never from command
line arguments, which would leak into process lists:

```bash
# Current key stays in MCP_GATEWAY_MASTER_KEY; export the new key separately.
export MCP_GATEWAY_NEW_MASTER_KEY="$(uv run python -m mcp_gateway.bootstrap --generate | cut -d= -f2-)"
uv run python -m mcp_gateway.bootstrap --rewrap
```

`--rewrap` re-wraps every stored secret (including encrypted MCP env values)
under `MCP_GATEWAY_NEW_MASTER_KEY` using the DSN in
`MCP_GATEWAY_DATABASE_URL`. Afterwards move the new key into
`MCP_GATEWAY_MASTER_KEY`/your secret store, restart the gateway, and unset
`MCP_GATEWAY_NEW_MASTER_KEY`. The keys must differ; errors report variable
names only.

## Migrating from `bootstrap.toml`

Existing deployments that still use a `bootstrap.toml` file translate its two
values directly into the environment variables, then remove the file:

- `[bootstrap].database_url` → `MCP_GATEWAY_DATABASE_URL`
- `[bootstrap].master_key` → `MCP_GATEWAY_MASTER_KEY`

The master key bytes are unchanged, so existing encrypted secrets and the
database schema/data remain compatible and need no re-encryption. The gateway
no longer reads `bootstrap.toml` or `MCP_GATEWAY_BOOTSTRAP`; remove the file
and any compose volume mount for it. Also remove legacy `GATEWAY_*` runtime
values when convenient: they were only ever imported once on a fresh database
(seeded into `app_config` / `app_secrets`) and are ignored afterwards.
`DOCKER_HOST` and `COMPOSE_PROJECT_NAME` remain Docker/compose deployment
wiring and `GATEWAY_TEST_*` are test-only; none configures application
settings.

For Docker Compose, copy `.env.example` to `.env` (or export host variables)
and set `MCP_GATEWAY_MASTER_KEY` plus `POSTGRES_USER`/`POSTGRES_PASSWORD`/
`POSTGRES_DB` as needed. `compose.yaml` assembles the app's
`MCP_GATEWAY_DATABASE_URL` from the Postgres service variables and fails fast
if `MCP_GATEWAY_MASTER_KEY` is unset.

## First run

1. Start Postgres (the app runs `alembic upgrade head` on boot).
2. Open the admin UI. `GET /api/admin/bootstrap-status` reports
   `needs_bootstrap` and `token_required` (true exactly while bootstrap is
   needed); `GET /api/setup/status` reports the wizard state and routes you
   to `/setup` when no admin exists.
3. Create the first admin account via `POST /api/admin/bootstrap`. The API
   takes an advisory lock so two simultaneous first-admin attempts cannot both
   succeed, and issues a session so the wizard can continue.

Creating the first admin is gated by a single-use setup token: there is no
unauthenticated first-admin window. While no admin exists, the server mints a
fresh token on **every startup** (per-boot rotation: each restart replaces
the stored hash and resets the attempt budget), stores only its hash in
Postgres, and logs one `setup_token=` line. Tokens from previous boots are
dead after a restart — the `setup_token=` line from the **latest** boot is
the only authoritative one; do not reuse earlier log lines. Retrieve it from
the server logs, for example `docker compose logs app | grep setup_token=`
(bare metal: the process's startup output), and paste it into the wizard's
**Setup token** field. A missing or wrong token is rejected with `403` and
counts against a budget of 10 failed attempts; at 10 the token is
invalidated — restart the gateway to mint a new one and read the new
`setup_token=` line. A successful bootstrap
(or the CLI below) clears the token permanently. The first-admin password
must be at least 15 characters and must not be a common or blocklisted
password (the policy applies to first-admin creation only, not login).

4. Choose authentication/audit settings. Every value is saved to
   `app_config` / `app_secrets`; secret values are never read back.
5. Click **Finish setup** (`POST /api/setup/complete`). The expected config
   revision is checked so a concurrent edit cannot silently be overwritten.

If another admin was created first, the wizard detects the conflict and resumes
at configuration instead of dead-ending. Refreshing also resumes at the
server-derived step. Deleting users or configuration never reopens setup.

## Recovery: create the first admin from the CLI

If the setup token is lost, or you prefer host-level recovery, an operator
with shell access to the gateway host can create the first admin directly —
host access is the authorization, so the command bypasses the setup token:

```bash
python -m mcp_gateway.cli create-admin --username <name> --password <password>
```

(Omit the flags to be prompted.) The command refuses when an admin already
exists, applies the same 15-character password policy, is audit-logged, and
closes the UI bootstrap path. There is no environment-variable preseeding.

## Secret handling

- Secrets are envelope-encrypted before storage.
- API reads return metadata and a masked hint, never plaintext.
- Rotation is audited; clearing a secret is explicit.
- The UI shows configured/not-set state and a write-only input.
