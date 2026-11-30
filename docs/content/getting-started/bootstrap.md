---
title: "Bootstrap & first-run setup"
section: "Getting started"
order: 2
---

# Bootstrap and first-run setup

All runtime configuration lives in Postgres and is edited in the admin UI. The
only bootstrap file is a local TOML that tells the gateway how to reach Postgres
and which master key encrypts secrets; it is not an application-config source.

## Generate the master key

```bash
python -m mcp_gateway.bootstrap --generate
```

Store the output safely. A lost key makes existing secrets unreadable. If you
need to replace the key, re-encrypt secrets first:

```bash
python -m mcp_gateway.bootstrap --rewrap old-bootstrap.toml new-bootstrap.toml
```

Both files are passed explicitly; no `bootstrap.toml` needs to exist in the
current directory. Use `python -m mcp_gateway.bootstrap --help` for all options.

## Create `bootstrap.toml`

```toml
[bootstrap]
database_url = "postgresql+asyncpg://gateway:<password>@<postgres-host>:5432/gateway"
master_key = "<base64 32-byte key>"
```

The `[bootstrap]` section is required. The filename is arbitrary;
`MCP_GATEWAY_BOOTSTRAP` points the process at it. Application values are no
longer read from `GATEWAY_*` at runtime: on upgrade, non-secret values are
imported into `app_config` and secrets into `app_secrets` (encrypted with the
master key) once, then the database wins. `DOCKER_HOST` and
`COMPOSE_PROJECT_NAME` are Docker/compose deployment wiring and
`GATEWAY_TEST_*` are test-only; none configures application settings.

The application fails fast on a missing or malformed bootstrap file. Master
keys must be valid base64 that decodes to exactly 32 bytes; placeholder values
are rejected.

## First run

1. Start Postgres (the app runs `alembic upgrade head` on boot).
2. Open the admin UI. `GET /api/admin/bootstrap-status` reports
   `needs_bootstrap`; `GET /api/setup/status` reports the wizard state and
   routes you to `/setup` when no admin exists.
3. Create the first admin account via `POST /api/admin/bootstrap`. The API
   takes an advisory lock so two simultaneous first-admin attempts cannot both
   succeed, and issues a session so the wizard can continue.
4. Choose authentication/audit settings. Every value is saved to
   `app_config` / `app_secrets`; secret values are never read back.
5. Click **Finish setup** (`POST /api/setup/complete`). The expected config
   revision is checked so a concurrent edit cannot silently be overwritten.

If another admin was created first, the wizard detects the conflict and resumes
at configuration instead of dead-ending. Refreshing also resumes at the
server-derived step.

## Secret handling

- Secrets are envelope-encrypted before storage.
- API reads return metadata and a masked hint, never plaintext.
- Rotation is audited; clearing a secret is explicit.
- The UI shows configured/not-set state and a write-only input.
