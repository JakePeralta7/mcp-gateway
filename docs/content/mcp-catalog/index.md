# MCP catalog

Catalog entries are stored in Postgres and managed from **MCPs → Catalog →
Catalog management**. The YAML files shipped in
`src/mcp_gateway/mcps/catalog_data/*.yaml` are presets: they seed a fresh
database once on first boot. After that the database is the source of truth —
editing a YAML file does not overwrite an existing entry. Deleting a seeded
entry leaves a tombstone so it stays deleted across restarts and upgrades.

Changes are validated, audited, and hot-reloaded across replicas over Postgres
`LISTEN/NOTIFY`. Existing MCPs pick up catalog changes on the next manager
reconcile; no app restart is required.

## Rules

- Keys must be 2–100 lowercase letters, digits, hyphens or underscores and start
  with a letter or digit. A key is immutable after creation.
- Unknown fields are rejected (`extra="forbid"`).
- A `secret` env var may not declare a `default`.
- `transport: http` requires `container_port`.
- Env var names must be unique and non-blank.
- An entry can't be deleted while an MCP still references its key.
- Invalid shipped YAML files are logged and skipped during seeding; one bad file
  cannot stop startup.

## Fields

| Field | Meaning |
| --- | --- |
| `key` | Stable catalog identifier (filename stem for shipped presets) |
| `name` | Display name |
| `description` | Short description shown in the UI |
| `image` | Container image (pinned or `:latest`) |
| `command` | Override the image command |
| `env` | Environment variables: `name`, `description`, `required`, `default`, `secret` |
| `persistent` + `data_path` | Mount a named data volume |
| `tool_annotations` | Default read-only / idempotent hints per tool |
| `transport` | `stdio` (default) or `http` |
| `container_port` | Required for `http` |
| `path` | HTTP path of the MCP endpoint |
| `publish` | Publish the port to the host (stdio-host gateways) |
| `network` | Docker network for the container |
| `headers` | HTTP headers, with `${ENV_VAR}` interpolation |

The admin API also returns `source` (`builtin` or `custom`), `seed_hash`,
`drifted`, `revision`, `updated_at`, and `updated_by`. These are read-only; a GET
response can be sent back to `PUT` unchanged.

## Complete preset example

```yaml
# catalog_data/github.yaml
key: github
name: GitHub
description: "GitHub API access: issues, PRs, repos, and more."
image: ghcr.io/github/github-mcp-server:latest
# command: []  # optional override
env:
  - name: GITHUB_PERSONAL_ACCESS_TOKEN
    description: "GitHub personal access token"
    required: true
    secret: true
  - name: GITHUB_TOOLSET
    description: "Comma-separated toolsets to enable"
    required: false
    default: "repos,issues,pull_requests"
# persistent: false
# data_path: /data
tool_annotations:
  default:
    readOnlyHint: false  # GitHub has write tools
  get_repository:
    readOnlyHint: true
transport: stdio
# container_port: 8080  # required if transport: http
# path: /mcp
# publish: false
# network: custom-net
headers:
  X-Custom-Header: "value"
```

`secret: true` declares that an env var is a credential. It never supplies the
credential itself — values are entered when an MCP is created and are stored on
that MCP, not in the catalog. Never commit real tokens to docs or YAML.

## Images and updates

Catalog images float on `:latest` by design. Upstream drift is accepted and
tracked out of band rather than pinned. The default pull policy is `missing`,
so an existing `:latest` is never re-pulled — to bump, remove the local image or
change `docker_default_pull_policy` in **Settings**.

Where reproducibility matters, pin an exact tag or digest in the catalog entry.

## Adding an entry

1. In **MCPs → Catalog**, choose **New entry**.
2. Set a unique key, name, description, image, and command.
3. Declare every env var, marking credentials as **Secret** with no default.
4. Save. The entry is live in all replicas immediately.
5. Click **Add to workspace** to create an MCP from it.

To add a shipped preset for a *new* key, add a YAML file under
`catalog_data/` and rebuild/restart; presets for keys already in the database
are ignored. The UI flags edited built-ins as **changed from shipped default**.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/mcp-catalog` | List entries plus global revision |
| `POST` | `/api/admin/mcp-catalog` | Create an entry |
| `PUT` | `/api/admin/mcp-catalog/{key}` | Update an entry |
| `DELETE` | `/api/admin/mcp-catalog/{key}` | Tombstone an entry |
| `POST` | `/api/admin/mcp-catalog/reload` | Reload the in-process snapshot |

Mutations accept an optional `expected_revision` query parameter. A mismatch
returns `409` so two admins cannot silently overwrite each other. Reads for
adding MCPs remain at `/api/admin/mcps/catalog`.

## See also

- [Transports](transports.md) — stdio vs http, addressing, env delivery
- [Lifecycle](lifecycle.md) — preflight, test, reconnect, pull, logs, events
- [Architecture → Connections](../architecture/connections.md)
