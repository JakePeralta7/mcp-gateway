# MCP catalog

Downstream servers are declared as YAML files in
`src/mcp_gateway/mcps/catalog_data/*.yaml`. They are loaded at import time, so
restart the app after editing (the wheel packages the YAML files).

## Rules

- The `key` field must equal the filename stem.
- Unknown keys are rejected (`extra="forbid"`).
- A `secret` env var may not declare a `default`.
- `transport: http` requires `container_port`.
- Invalid files are logged and skipped; one bad entry cannot stop startup.

## Fields

| Field | Meaning |
| --- | --- |
| `key` | Stable catalog identifier (filename stem) |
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

## Complete example

```yaml
# catalog_data/github.yaml
key: github
name: GitHub
description: "GitHub API access: issues, PRs, repos, and more."
image: ghcr.io/github/github-mcp-server:latest
# command: []  # optional override
env:
  - name: GITHUB_PERSONAL_ACCESS_TOKEN
    description: "GitHub personal access token (repo, read:org, read:user scope)"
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

## Images and updates

Catalog images float on `:latest` by design. Upstream drift is accepted and
tracked out of band rather than pinned. The default pull policy is `missing`,
so an existing `:latest` is never re-pulled — to bump, remove the local image or
change `GATEWAY_DOCKER_DEFAULT_PULL_POLICY`.

Where reproducibility matters, pin an exact tag or digest in the YAML entry.

## Adding an entry

1. Create `catalog_data/<key>.yaml`.
2. Set `key` to the filename stem.
3. Declare every env var, marking secrets `secret: true` and never giving them
   a default.
4. Restart the gateway.
5. Create the MCP from **MCPs → Catalog** in the UI.

## See also

- [Transports](transports.md) — stdio vs http, addressing, env delivery
- [Lifecycle](lifecycle.md) — preflight, test, reconnect, pull, logs, events
- [Architecture → Connections](../architecture/connections.md)