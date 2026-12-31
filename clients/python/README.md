# mcp-gateway-client

Python client for the mcp-gateway public REST API (`/api/v1`), maintained in
`clients/python` in the [mcp-gateway](https://github.com/JakePeralta7/mcp-gateway)
repository.

The client is layered: a transport layer (httpx behind injectable protocols), a
typed RFC 9457 error hierarchy for mcp-gateway's problem envelope (`code`,
`detail`, `errors`, `blockers`, `request_id`), a retry policy and pagination
helpers, a declarative operation registry covering the committed public
contract, an ordered plugin chain (bearer auth, correlation, redaction,
telemetry, URL guard), an executor that owns retries and error mapping, typed
resources and the `McpGatewayClient`/`AsyncMcpGatewayClient` facades.

The wire models are generated from `contracts/openapi-v1.json`, the versioned public
contract exported by the gateway; the client never imports server code.

Generic runtime primitives (bounded httpx transport, retry constants, redaction
and testing doubles) come from the exact-pinned PyPI dependency
`quoin-client==0.1.0`; host-owned models, operations, resources, facade, error
taxonomy/messages and codegen/contract scripts remain in this package.

## Install

Python 3.14 or newer is required.

Distribution is tag-gated and operator-approved: `mcp-gateway-client` is set
up for PyPI Trusted Publishing, but it is a pre-release until a
`mcp-gateway-client-v<version>` tag runs that workflow with operator approval.
Nothing is claimed to be live on PyPI before then; build and consume the local
wheel (`uv build --no-sources` in this directory) until the release is
published.

Once the release is published, install the exact pin:

```console
uv add mcp-gateway-client==0.1.0
```

or with pip:

```console
pip install mcp-gateway-client==0.1.0
```

## Quick start

```python
from pydantic import SecretStr

from mcp_gateway_client import McpGatewayClient

with McpGatewayClient(
    "https://gateway.example.com",
    SecretStr("mcpapi_..."),
    allow_private_network=True,  # only for a local/intranet gateway
) as client:
    me = client.me.get()  # typed SessionUserOut in me.data
    workspaces = client.workspaces.list()  # RootModel[list[WorkspaceOut]]
    for workspace in workspaces.data.root:
        print(workspace.id, workspace.name)
```

The token is a `SecretStr` and is only ever written into the `Authorization`
header. It never appears in a repr, log line, error message or recorded request
repr, and `token_configured` is the only token state exposed.

Every operation is also reachable through
`client.execute("<operation id>", path_params=..., query=..., body=...)` (see
`python -m mcp_gateway_client.registry --check` for the table).

## Async quick start

```python
from pydantic import SecretStr

from mcp_gateway_client import AsyncMcpGatewayClient

async with AsyncMcpGatewayClient("https://gateway.example.com", SecretStr("mcpapi_...")) as client:
    result = await client.execute("getAdminAuditColumns")
```

`AsyncMcpGatewayClient` exposes `execute` (the operation registry is the same)
and `aclose`; typed resources are synchronous by nature, matching the Dispatch
reference client.

## Resource coverage

Every operation in the public contract is registered and wrapped by exactly one
typed resource method (the contract check enforces exact coverage).

| Resource | Ops | Methods |
| --- | --- | --- |
| `client.me` | 1 | `get` |
| `client.workspaces` | 19 | `list`, `create`, `get`, `list_members`, `add_member`, `update_member`, `remove_member`, `list_groups`, `share_group`, `unshare_group`, `list_invitable_users`, `list_invitable_groups`, `transfer_ownership`, `list_mcp_catalog`, `list_mcps`, `list_agents`, `list_policies`, `cache_stats`, `query_audit` |
| `client.admin_workspaces` | 9 | `list`, `create`, `get`, `update`, `delete`, `list_members`, `add_member`, `update_member`, `remove_member` |
| `client.groups` | 3 | `list`, `get`, `list_members` |
| `client.mcps` | 5 | `list`, `get`, `list_events`, `preflight`, `test` |
| `client.agents` | 5 | `admin_list`, `admin_get`, `admin_tools`, `list`, `get` |
| `client.policies` | 6 | `list`, `create`, `get`, `update`, `delete`, `replace_permissions` |
| `client.cache` | 2 | `stats`, `clear` |
| `client.skills` | 5 | `list_entries`, `get_entry`, `list_sources`, `get_source`, `list_source_revisions` |
| `client.audit` | 2 | `list`, `columns` |

Excluded by policy (never in the public contract): the `/mcp/{guid}` data
plane, OAuth facade redirects, approval HMAC routes, public skill-catalog token
routes, token management, the auth lifecycle, settings/config/secrets, user
administration, MCP catalog administration and credential creation/rotation.

## Errors

Failures raise a subclass of `McpGatewayClientError` carrying the envelope:

```python
from mcp_gateway_client import ConflictError, McpGatewayClientError

try:
    client.policies.delete(42)
except ConflictError as error:
    print(error.code, error.detail, error.request_id)
    print(error.blockers)  # ("policy still attached",)
    print(error.fields)  # {"name": ["at most 64 characters"]}
except McpGatewayClientError as error:
    print(error.status, error.code, error.request_id)
```

Status mapping: 400/422 `ValidationFailedError`, 401 `AuthenticationError`,
403 `PermissionDeniedError`, 404 `NotFoundError`, 409 `ConflictError`,
429 `RateLimitedError` (with `retry_after`), 5xx `ServerError`. Transport
failures are `TransportError`; undecodable successful bodies are
`ProtocolError`.

## Retries, timeouts and safety

- Retries repeat safe methods only (`GET`/`HEAD`/`OPTIONS`/`TRACE`), on
  transport errors and 429/502/503/504, with full-jitter backoff and total
  attempt/elapsed budgets. `PUT`/`DELETE` retry only when the operation
  declares it safe; `POST`/`PATCH` never retry.
- Timeouts are finite and bounded (120 s per value, no "no timeout" option).
- TLS verification is always on and redirects are always off, with no switch.
- Only `Authorization: Bearer` is supported: no cookies, no CSRF.

## Pinning for consumers

The client major tracks the mcp-gateway API path major (0.x while the API is
0.x; 1.x once it is `/api/v1` 1.0). In committed manifests consumers declare an
exact pin, `mcp-gateway-client==0.1.0`, and commit their lockfile; no ranges,
path sources or vendored copies.

## License

MIT. See [LICENSE](LICENSE).
