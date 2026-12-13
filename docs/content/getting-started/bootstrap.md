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
