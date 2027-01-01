---
title: "Security"
section: "Security"
order: 13
---

# Security

## Admin sessions

- The admin UI uses a signed session cookie (`session_cookie_name`).
- Sessions expire after `session_ttl_hours` and are purged in the
  background.
- Set `session_cookie_secure=true` when serving over HTTPS. Configuration is
  rejected outright when `public_base_url` uses `https://` while
  `session_cookie_secure` is `false`.
- The first login bootstraps the admin user; the bootstrap and login endpoints
  (plus `/oauth/register` and `/oauth/token`) are rate-limited to 5 requests
  per 60 seconds per client. Counts live in Postgres (`rate_limit_counters`),
  so the limit is shared across replicas and survives restarts.

## CSRF protection (D6)

Cookie-authenticated writes are protected by a signed, session-bound
double-submit token -- SameSite is no longer the control, only a
defense-in-depth layer.

- At login, first-admin bootstrap, and OIDC callback completion the
  gateway sets the `mcp_csrf` cookie next to the session cookie. It is
  deliberately not HttpOnly (the SPA must read it), and otherwise follows
  the session cookie posture: `Path=/`, `SameSite=strict`, and `Secure`
  exactly when `session_cookie_secure_effective` is set. On the
  LAN-direct HTTP posture (see below) neither cookie is `Secure`; the
  double-submit check still applies in full. When `public_base_url` is
  HTTPS, configuration with `session_cookie_secure=false` is rejected
  outright, CSRF cookie included.
- The token is `nonce.expiry.mac`: an HMAC-SHA256 over the token version,
  the SHA-256 binding of the raw session cookie, a random nonce, and an
  embedded expiry (lifetime follows `session_ttl_hours`, so a token dies
  with its session). A token minted for one session is invalid for any
  other, and expiry is checked server-side. The signing key is the
  `csrf_secret` setting: generated once at first boot, stored encrypted
  in `app_secrets`, shared by all replicas, never logged. Rotating it
  (effective on restart) invalidates outstanding CSRF tokens.
- Every state-changing request (POST/PUT/PATCH/DELETE) that carries the
  session cookie must echo the cookie value in the `X-CSRF-Token`
  header; the server compares cookie and header in constant time and
  validates the HMAC against the presented session. Missing, mismatched,
  tampered, expired, or wrong-session tokens get
  `403 {"detail": "csrf_invalid"}` -- with a freshly minted `mcp_csrf`
  cookie on the response, so the next attempt can succeed. The SPA
  surfaces that 403 as a normal API error and never silently retries.
  Safe methods and safe `/api` reads also re-mint a missing/expired
  CSRF cookie, so a cleared cookie recovers without re-login.
- Exemptions (the route's own auth still applies in every case):
  session-establishing endpoints (`/api/auth/login`,
  `/api/admin/bootstrap`; OIDC authorize/callback are safe GETs),
  `/healthz`, `/readyz`, `/metrics`, the bearer-authenticated MCP
  endpoint (`/mcp/*`, API keys / OAuth JWTs -- no ambient cookie
  credential), the OAuth/AS-facade and public skill-catalog protocol
  endpoints (`/oauth/*`, `/.well-known/*`), the HMAC-signed HITL
  approval callbacks (`/api/approvals/*`), and any request that carries
  no session cookie at all.
- Behind a reverse proxy, the proxy must pass both cookies through
  untouched (they are host-only `Set-Cookie` values on `Path=/`; do not
  strip or rewrite them). Terminating TLS at the proxy means setting
  `public_base_url` to the HTTPS origin and `session_cookie_secure=true`
  as described under LAN-direct deployment below.

## API tokens for the REST API (EAB-78)

The admin REST API also accepts `Authorization: Bearer mcpapi_...` API
tokens (hub ADRs 0022, 0033 and 0014; ecosystem ADRs live only in the
`master` hub). ADR 0033 records the mcp-gateway implementation profile.
They are a control-plane credential, completely separate from agent
`mcpk_` keys, which still authenticate only `/mcp/{agent_guid}`.

- **Storage.** 256-bit random secret, shown once at creation/rotation.
  Only its SHA-256 hex digest is stored (unique index) plus a short display
  prefix. It never appears in logs, audit rows, error details or reads.
- **Ownership.** A token belongs to exactly one admin user or OIDC user.
  User-owned tokens cannot call `/api/admin/*`; admin-owned tokens can use
  the admin API except the forbidden families below.
- **Scopes.** `read`/`write` only (write implies read; default read). Safe
  methods need read, unsafe methods need write, except explicitly pinned
  read-only POSTs (MCP preflight/test). The server-side dependency is the
  authorization boundary.
- **Never allowed for tokens.** Whatever the method: token management,
  login/logout/OIDC, bootstrap/setup, config/settings/secrets, user
  administration, HITL approvals, ad-hoc audit SQL, MCP catalog
  administration (its read models repeat header/default values that may be
  literal credentials), and agent/skill credential creation or rotation.
  Unsafe methods are also refused on MCP configuration (env secrets,
  reconnect, pull-image), skill catalog and skill-source mutations, group
  identity mutations, and agent updates/deletes; container log tails are
  refused too (unredacted downstream output). The pinned read-only POSTs
  (MCP preflight/test) remain available. A valid token on a forbidden
  operation returns `403 scope_forbidden`.
- **Precedence.** A bearer header is exclusive: invalid, expired, revoked
  or disabled-owner tokens are one uniform `401` and never fall back to the
  cookie. CSRF is waived only after the bearer token validates in the
  database -- and never on login/logout/OIDC/token-management/setup/bootstrap
  paths. Token-authenticated responses carry `Cache-Control: no-store`.
- **Lifetime.** Expiry is required (90-day default, 365-day maximum), there
  is no never-expires option, revocation is immediate and rotation is
  atomic. `last_used_at` is updated at most once per minute and a failed
  update never fails the request.
- **Management.** Session-only `/api/auth/tokens` (list/create/revoke/
  rotate) and the API access page in the UI (available to admin and user
  sessions). Create/rotate are limited to 10 per minute per principal with
  at most 20 active tokens; audit events record id, name, prefix and scopes
  only.
- **Versioning.** Programmatic clients use the `/api/v1` prefix (additive
  alias of `/api`); the committed public contract is `contracts/openapi-v1.json`.
## LAN-direct deployment (hub ADR 0046 / decision D1)
The shipped compose stack publishes the app port on **all host interfaces**
(`${MCP_GATEWAY_PORT:-8001}:80`, no loopback bind) by deliberate operator decision (hub ADR 0046): LAN clients
and agents reach the gateway directly over plain HTTP. Treat the LAN as the
trust boundary - anyone on it can reach the login page and the agent
endpoints (agent authentication still applies, but network reachability
alone is not a control). Only publish this port on a trusted LAN.

- `session_cookie_secure=false` is correct for this LAN-HTTP posture. When
  `public_base_url` uses `https://`, configuration with
  `session_cookie_secure=false` is rejected outright (see Admin sessions).
- Exposing the gateway beyond the LAN requires more than flipping a flag:
  terminate HTTPS at a reverse proxy, set `public_base_url` to the HTTPS
  origin, set `session_cookie_secure=true`, and limit `trusted_proxies` to
  that proxy's addresses. `trusted_proxies` defaults to empty (trust
  nobody): `X-Forwarded-For` is ignored unless the direct peer is a listed
  proxy CIDR, so a direct client cannot spoof its address.
- Keep `/metrics` off the LAN-reachable surface too, or behind the proxy
  ACL: it is unauthenticated (see Middlewares).

The app container itself is hardened for this exposure: it runs as the
non-root `gateway` user (uid/gid `10001`) with a read-only rootfs,
`cap_drop: [ALL]`, and `no-new-privileges`. Its only writable paths are the
mounted volumes - the audit spool, the MCP env-file directory, and the
shared CA bundle volume - plus a `/tmp` tmpfs for tempfile fallbacks and
upload spooling. The raw Docker socket still never enters the app
container (see Docker access).

Upgrade note: volumes and host directories created by the older root-run
image are root-owned and must be chowned to uid `10001` before the first
start under the new image - the `audit_spool` and `mcp-gateway-ca` volumes
(recursively; spooled audit files are owner-only) and the host
`/var/lib/mcp-gateway/env` directory. Fresh volumes inherit ownership from
the image. Bootstrap credentials are supplied through the
`MCP_GATEWAY_DATABASE_URL` and `MCP_GATEWAY_MASTER_KEY` environment variables
(no bootstrap file is mounted); both are scrubbed from child MCP container
environments.

## RBAC

- Workspaces contain MCPs, agents, policies, and memberships.
- Policies grant `(mcp_id, tool_name)` permissions to agents. A permission
  may instead carry `tool_class` (`read|write|destructive`, D5): with
  `tool_name` NULL it grants every tool in that annotation-derived class
  (`destructiveHint` => destructive, else `readOnlyHint` => read, else
  write; missing annotations classify as write). With `tool_name` set the
  grant is exact and `tool_class` does not affect matching. `tool_name`
  NULL with `tool_class` NULL (or legacy `"*"`) stays the whole-MCP
  wildcard for rows already in the database, but policy writes reject
  that form for high-privilege MCPs (catalog `high_privilege: true`:
  GitHub, ClickHouse, TrueNAS, S3) with guidance to set `tool_name` or
  `tool_class`. See HITL approvals for the `requires_hitl` confirm
  fallback when no webhook is configured.
- `tools/list` is filtered per agent and `tools/call` is enforced server-side.
- Grant caches are invalidated when roles, policies, or agents change — locally
  and on every other replica via Postgres `NOTIFY`
  (`mcp_gateway_policy_grants`). The cache TTL (`rbac_cache_ttl`, default 30s)
  is only a backstop if a notification is missed.
- Per-agent quotas: `agent_tool_calls_per_minute` (default 0 = unlimited)
  caps each agent's permitted tool calls per minute, counted in the same
  Postgres counters. The check runs after RBAC/IP resolution and before
  HITL/cache; over-limit calls are denied and audited as `tool_call_denied`
  with reason `quota_exceeded`.

Agents see namespaced tool names: `{workspace_slug}__{mcp_slug}__{tool_name}`.

## Agent API key rotation reminders (D9)

Agent API keys never expire on a timer: expiry stays optional and there is
no forced expiry anywhere. Instead the gateway flags keys that are due for
rotation and leaves authentication exactly as it was -- **a due key still
authenticates**, and a non-expiring key is never rejected for its age.
Reminders are a nudge, never a gate.

- Thresholds: a key is due when it is **90 days old** or when its expiry is
  **within 30 days** (an already-expired key is reported as `expired`; its
  validity is still decided by the auth layer, unchanged). Gateway agent
  keys carry no expiry field today, so the in-service reminder is the age
  check and `days_until_expiry` is `null`. Age is key age: it is measured
  from when the current key was issued (creation or last rotation).
  Agents that predate that timestamp were backfilled from the agent
  record's `created_at` when it was introduced, so their clock started at
  agent creation until their first rotation.
- Surfacing: agent API responses carry `age_days`, `days_until_expiry`,
  `rotation_due`, and `rotation_reasons` (`age_exceeded`, `expiring_soon`,
  `expired`). The Agents page shows a warning badge naming the reason
  (for example "Rotation due — 120 days old") on due keys.
- Rotating: use the rotate-key action on the Agents page (the new key is
  shown once; the old key stops working immediately, so update the
  client's configuration right away) -- rotating also restarts the
  reminder clock, so the badge clears -- `POST /api/admin/agents/{id}/rotate-key`
  for admins, or `POST /api/user/agents/{id}/rotate-key` on the user
  self-service API.
- Session cookies, CSRF tokens, approval tokens, and OIDC/JWT credentials
  already hard-expire by design; they are not part of this reminder policy.

## GitHub MCP credential prep (D2): toolsets, fine-grained PAT, grant split

Status: **in-repo preparation only (T16).** Nothing in this section has
changed a live credential, a live policy row, or a running MCP. The live
GitHub MCP still uses the classic PAT (scopes repo, read:org, read:user)
and the live sole policy still grants GitHub through a NULL tool_name
whole-MCP row (permission id 42 in the live DB, not in git). Until the
approval-gated live swap below happens, that classic PAT plus wildcard
remain the live risk, tracked by D2: the classic token reaches every
repository its owner can access, and the wildcard row reaches every tool
the GitHub server enables, present and future. The user creates/rotates
the replacement credential live; agents prepare catalog, grants, and
toolsets in-repo only.

### Toolset decision (catalog)

GITHUB_TOOLSETS in catalog_data/github.yaml is now the explicit list
context,repos,issues,pull_requests,users,copilot,actions (50
agent-visible tools on ghcr.io/github/github-mcp-server:v2.3.0,
explicit version tag / tag-only reference, image unchanged). This is the upstream v2.3.0 default
toolset expansion plus actions, spelled out. Two upstream facts behind
the count, both from the v2.3.0 source rather than the README prose:

- The inventory builder derives the default toolsets from the
  Default: true flags in pkg/github/tools.go, which include copilot.
  The README tool-configuration sections list only five default
  toolsets (context, repos, issues, pull_requests, users) and omit
  copilot; the source metadata wins. The 50 count also only reconciles
  with copilot included (runbook step 3 re-verifies the live count).
- Not counted in the 50: ui_get (context toolset, but app-only
  visibility metadata, omitted for clients without MCP Apps UI
  support), and the feature-flagged-off tools: get_file_blame,
  issue_dependency_read/write, issue_artifact_read/write,
  find_duplicate, pull_request_artifact_read/write, and the granular
  issue/PR variants that replace the consolidated tools only when
  their feature flags are on. No feature flags are enabled in the
  catalog, so none of those are in the current surface.

Retained toolsets, one justification each (also in the YAML header):

| Toolset | Tools | Why retained |
| --- | --- | --- |
| context | 3 | get_me/get_teams/get_team_members identity context; upstream default |
| repos | 20 | Repository and search families behind the renamed tools; upstream default |
| issues | 10 | Issue family behind the renamed tools (issue_read, issue_write, get_label via this toolset); upstream default |
| pull_requests | 10 | Pull-request family behind the renamed tools (pull_request_read, pull_request_review_write); upstream default |
| users | 1 | search_users; upstream default, usage unknown (retained: unknown is not unused) |
| copilot | 2 | assign_copilot_to_issue, request_copilot_review; upstream default in source, usage unknown (retained, same reason) |
| actions | 4 | CI verification after landings: actions_list, actions_get, actions_run_trigger, get_job_logs |

Excluded toolsets (16): git, orgs, governance, code_quality,
code_security, secret_protection, dependabot, notifications,
discussions, gists, security_advisories, projects, stargazers, labels,
copilot_automations, copilot_issue_intents. None is in the current
default set and no in-repo evidence of ecosystem use was found for any
of them, so excluding them changes nothing today; spelling the retained
list out stops a future upstream release that adds a toolset to default
from silently expanding this MCP at the next image bump. Note labels:
get_label stays available through the issues toolset; only the labels
toolset's own tools (label_write, list_label, its get_label variant) are
out. Usage evidence itself is thin by construction: agents call GitHub
through the gateway, so in-repo evidence covers the renamed-tool
families (repos/issues/pull_requests/search) and Actions (CI checks
after landings). Usage of context, users, and copilot tools is labeled
unknown in the T16 report, not unused, and no currently-enabled toolset
was dropped on that basis.

### Fine-grained PAT target (catalog guidance)

The GITHUB_PERSONAL_ACCESS_TOKEN catalog description now targets a
repository-scoped fine-grained PAT (required: true, secret: true, no
default; classic PATs marked deprecated/to-be-replaced per D2).
Repository access: only the allowlisted JakePeralta7 ecosystem repos
the workspace uses, selected explicitly. Never select All repositories.

Repository permissions, derived per enabled toolset family from the
upstream per-tool scope declarations (classic scopes upstream; the
fine-grained names below are the derived target set, to be confirmed
at the live swap):

| Toolset family | Fine-grained repository permissions | Basis |
| --- | --- | --- |
| (base, all repos) | Metadata: read | Always-on base permission for repository tokens |
| repos | Contents: read+write | Files, branches, commits, tags, releases, collaborators read; file/branch writes |
| issues | Issues: read+write | issue_read/issue_write, comments, sub-issues, labels (get_label), issue types/fields reads |
| pull_requests | Pull requests: read+write | PR read/create/update/merge, review write incl. submit, replies, pending-review comments |
| actions | Actions: read+write | actions_list/get, get_job_logs, actions_run_trigger (run/rerun/cancel/delete logs) |
| copilot | (no separate permission in base set) | assign_copilot_to_issue rides on Issues write; request_copilot_review on Pull requests write (both upstream classic scope repo) |
| context, users | (no repository permission in base set) | get_me needs no scope upstream. get_teams/get_team_members are classic read:org tools with no repo-permission equivalent for user-owned repos, and search_users (upstream public-read repo scope) searches users, not repo contents. They may return limited data under a repo-scoped token; do not widen the token to org membership for them |

Conditional and deliberately not in the base set:

- Workflows: write. Required only when create_or_update_file,
  push_files, or delete_file touches a path under .github/workflows/
  (upstream raises a dynamic classic workflow-scope challenge for
  those paths). Grant it in the PAT, or accept those paths fail at the
  GitHub API while all other paths work.
- Administration: not granted. delete_repository needs the classic
  delete_repo scope upstream (fine-grained Administration write), and
  create_repository/fork_repository create repositories outside any
  repo allowlist. Administration write on allowlisted repos is a
  separate, deliberate decision; without it those tools fail closed at
  the GitHub API and the rest of the repos toolset is unaffected.
  Whether create_repository works at all under a repo-scoped
  fine-grained token is unverified and must not be assumed.

Expiry (D9): set an expiration date on the PAT and a rotation reminder
when minting. A token with no expiry needs an explicit, recorded
acceptance by the operator instead of a reminder.

### Grant-split plan: replacing the NULL-tool wildcard (target only)

**No rows change in T16.** The live policy keeps its NULL tool_name row
(permission id 42). The target structure below is the exact input for
the approval-gated live migration and for the class-HITL code support
in T17 (D5): replace the single wildcard row, in the same policy and
for the same agents, with 50 explicit tool_name rows on the GitHub MCP,
grouped by class. Classification evidence: upstream ReadOnlyHint
(true = read), DestructiveHint where present, and tool/method names
for consolidated tools whose methods include a destructive operation
(merge_pull_request has no destructive hint upstream but merges code;
pull_request_review_write can submit_pending and delete_pending; both
are destructive class here).

Read class, 29 rows (requires_hitl: false):

- context: get_me, get_teams, get_team_members
- repos: get_commit, list_commits, list_branches, get_file_contents,
  list_tags, get_tag, list_releases, get_latest_release,
  get_release_by_tag, list_repository_collaborators,
  search_repositories, search_code, search_commits
- issues: issue_read, search_issues, list_issues, list_issue_types,
  list_issue_fields, get_label
- pull_requests: pull_request_read, list_pull_requests,
  search_pull_requests
- users: search_users
- actions: actions_list, actions_get, get_job_logs

Write class, 16 rows (requires_hitl: false):

- repos: create_or_update_file, create_repository, fork_repository,
  create_branch, push_files
- issues: issue_write, add_issue_comment, update_issue_comment,
  sub_issue_write
- pull_requests: create_pull_request, update_pull_request,
  update_pull_request_branch, add_reply_to_pull_request_comment,
  add_comment_to_pending_review
- copilot: assign_copilot_to_issue, request_copilot_review

Destructive class, 5 rows (requires_hitl: true, target):

- repos: delete_file, delete_repository
- pull_requests: merge_pull_request, pull_request_review_write
- actions: actions_run_trigger

HITL target under D5 (HITL-when-configured, implemented by T17): only
the destructive class gets requires_hitl: true. When the policy has a
hitl_webhook_url configured, those five calls pause for a human
decision (see [HITL approvals](approvals.md)). When no webhook is configured, D5
fails open to its own confirmation instead of blocking: the
accepted cost is that destructive tools work without human approval
until a webhook is set up. Read and write rows keep requires_hitl:
false either way. Per-tool rows are the unit: if a future toolset
change adds a tool, it is ungranted until a row is added here deliberately.

Implemented gateway semantics (T17, no live rows changed):

- Class grants: a permission with `tool_class` set and `tool_name` NULL
  matches only tools whose annotations classify into that class
  (destructiveHint => destructive, else readOnlyHint => read, else
  write). The destructive-class rows above may therefore be replaced
  at live-migration time by one `tool_class: destructive` +
  `requires_hitl: true` row, or kept as the 5 explicit rows; exact-name
  rows are unaffected by class matching.
- HITL-when-configured: a matched `requires_hitl` grant with a covering
  policy webhook follows the unchanged approval flow (any `confirm`
  argument is left as supplied). Without a webhook the call proceeds
  only when the top-level argument `confirm` is exactly `true`; the
  gateway strips `confirm` before forwarding and records
  `hitl_confirm_fallback: true` plus `tool_class` in the tool-call
  audit details. Missing/false/non-true `confirm` denies with reason
  `hitl_confirm_required` (the old `hitl_no_webhook` deny is retired).
  Confirm-fallback calls are never served from, or stored to, the
  response cache.
- Write-time guardrails: bogus `tool_class` values are rejected (400),
  whole-MCP wildcard rows for high-privilege MCPs are rejected (400;
  legacy DB rows keep working until the approved live migration), and
  `requires_hitl` rows no longer need a webhook at write time.

Migration order (each step approval-gated live; verify before the next):

1. Toolsets first. Apply the explicit toolsets list to the live GitHub
   MCP instance (catalog default is already updated in-repo). This is
   expected to be a no-op in tools: same 50 names. Verify tools/list
   count and names against the snapshot from runbook step 0.
2. PAT swap second, under user approval. Create the fine-grained PAT
   and set it on the live instance (runbook steps 1-3). Verify one
   read call and the audit row.
3. Grant rows last, via the admin API (or DB under approval at the
   operator discretion). Add the 50 explicit rows to the policy,
   verify tools/list per agent is unchanged, spot-check the
   destructive-class requires_hitl flag is stored as intended, then
   remove the NULL tool_name row (permission id 42). Removal is the
   point of no wildcard return; rollback restores it (runbook).

### Live-swap runbook (user-gated; not executed by T16)

Blast radius until the swap: the classic PAT (repo scope over every
repository the owner can access) plus the NULL-tool wildcard grant
remain live. Nothing below reduces that risk until step 2 completes;
step 4 removes the wildcard half. Tracked by D2.

0. Snapshot before touching anything (read-only): record the live
   GitHub MCP instance env (GITHUB_TOOLSETS value; for the PAT record
   only that a classic PAT is set, never its value in docs or tickets),
   the tools/list count and full name list an agent sees (expected:
   50 names matching the grant-split lists above), and the live policy
   permission rows incl. the NULL tool_name row id 42. Export via the
   admin API where available.
1. Create the fine-grained PAT (user, in GitHub settings; this step is
   never done by agents): resource owner JakePeralta7; repository
   access = the explicitly selected allowlisted ecosystem repos (for
   example master, ui-components, Icons, Plogger, Ampy3, mcp-gateway,
   Dispatch, forgejo-mcp, clickhouse-mcp, truenas-mcp, huggingface-mcp,
   s3-mcp; confirm against the workspace actual repo set before
   minting, and never choose All repositories); repository permissions
   per the table above (Metadata read; Contents, Issues, Pull
   requests, Actions read+write; Workflows write only if workflow-file
   edits must work; no Administration in the base set); set an expiry
   and a rotation reminder (D9).
2. Set credentials on the live instance (approval-gated admin action,
   not done here): put the new PAT in the live GitHub MCP instance
   GITHUB_PERSONAL_ACCESS_TOKEN env value (secret, entered in the
   admin UI/API; catalog values are never committed), set
   GITHUB_TOOLSETS to the explicit list if the instance overrides the
   catalog default, and reconnect/reconcile the MCP so the new env
   takes effect.
3. Verify: tools/list count is still 50 and the names match the
   step-0 snapshot and the grant-split lists (if the pre-swap count
   was not 50, stop and reconcile against the taxonomy notes above
   before proceeding; in particular the copilot toolset inclusion is
   the known docs-versus-source discrepancy). Then make one read call
   on an allowlisted repo (for example get_me, or list_issues on an
   allowlisted repo) and confirm success plus its audit row. Do not
   smoke-test a destructive tool for verification.
4. Grant rows last (approval-gated): add the 50 explicit rows per the
   grant-split lists (destructive class requires_hitl: true as the T17
   target), verify per-agent tools/list is unchanged, then remove the
   NULL tool_name row. If T17 class-HITL support is not yet live, the
   requires_hitl flag is stored intent for it; do not remove the
   wildcard before the explicit rows verify.
5. Close out: revoke the superseded classic PAT in GitHub settings
   once the fine-grained token is verified (user action), and record
   the expiry/rotation-reminder date with the change record.

Rollback, at any step: restore the prior PAT env value on the live
instance and the prior toolsets string (pre-T16 catalog default:
default,actions; earlier history also has the mcp/github image pin),
reconnect the MCP, and re-verify the tools/list count and one read
call. For the grant step, rollback is adding the NULL tool_name row
back and removing the explicit rows. Rollback authority and timing are
the same approval as the step being rolled back; partial rollback (new
PAT with old toolsets, or explicit rows with the wildcard still
present) is safe and preferable to leaving a half-swapped instance
unreconciled.

## Middlewares

| Middleware | Effect |
| --- | --- |
| Trace ID | Attaches a request trace ID for logs and audits |
| Transport security | Enforces HTTPS/header policy in production |
| Request size limit | Rejects bodies over `max_request_size_mb` |
| Rate limit | Throttles login, bootstrap, `/oauth/register` and `/oauth/token` (Postgres-backed, shared across replicas) |
| Metrics | Counts requests/latency with bounded labels (no body/PII) |

Order, rate-limit rules, and metrics exclusions are declared in
`middleware/registry.py`; `scripts/check_architecture.py --middleware` fails on
duplicate priorities or an auth route without a policy. Stream-safe middlewares
remain raw ASGI so the MCP stream is untouched.

`GET /metrics` is deliberately unauthenticated so Prometheus can scrape it.
Expose it only on an internal network or behind your reverse proxy's ACL; it
carries counts and timings, never tool arguments or credentials. The admin
audit log is different: by default (`audit_arguments_mode=full`) it deliberately
stores full tool arguments (which may include secrets or personal data), so
restrict `/api/admin/audit*` to trusted operators and secure the ClickHouse
store — or set `audit_arguments_mode=keys_hash` to store only argument keys
plus their hash. The D7 tradeoff keeps `full` but bounds it: audit rows
expire after 90 days by default (`audit_retention_days=90`); set
`audit_retention_days=0` only as a deliberate retain-forever opt-out (note
that returning to 0 does not remove an already-applied ClickHouse TTL).

## MCP containers

Containers are hardened by default:

- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root filesystem with `tmpfs` for `/tmp` and `/var/tmp`
- `--init`
- Memory, CPU, and PID limits (see [Configuration](../operations/configuration.md))
- stdio MCP containers launch with `--network none` by default: they can
  neither reach the host nor other containers. A catalog entry opts into a
  network tier explicitly (see Network tiers below); `host`, `bridge`,
  `default`, and arbitrary network names are rejected.

The gateway process environment is scrubbed before spawning the Docker CLI:
`GATEWAY_*`, `UV_*`, `VIRTUAL_ENV`, `PYTHONHOME`, `PYTHONPATH`, and `.venv`
PATH entries never reach MCP containers.

MCP environment variables are delivered through a private `0600` env file in
the daemon-visible `mcp_env_dir` and removed after the container starts. The
shipped Compose stack mounts that directory at the same absolute path on the
host and in the app; `argv` delivery remains an explicit, less-safe override.

## Network tiers (T24a + T24b)

Spawned MCP containers join **exactly one** Docker network — their catalog
tier. The launch path enforces this (a single `--network` value per
container, clamped at argv construction), so no MCP can attach to two tiers
at once.

| Tier | Catalog `network` | Actual network | Who is attached | Reachability |
| --- | --- | --- | --- | --- |
| none | unset (stdio) or `none` | `--network none` | nobody | No host, container, or internet reachability. Local-only stdio MCPs (`everything`, `memory`, `sequential-thinking`, `time`). |
| gateway | unset (http) or the configured gateway network name (`mcp_gateway_network`, default `mcp-gateway-net`) | `mcp-gateway-net` | `app`, gateway-tier MCPs | Full peering with the app and other gateway-tier MCPs plus NAT egress. Reserved for MCPs the app must reach or whose need is unknown (backward-compatible default). Today only `poznote` (http: the app dials it by container name). |
| egress (open) | `egress` (or the configured egress network name, `mcp_egress_network`, default `mcp-egress-net`) | `mcp-egress-net` (`internal: false`, NAT) | open-egress MCPs only — **not** the app | NAT outbound egress (internet APIs and operator LAN hosts) with no peering: these MCPs cannot resolve or dial the app, the socket-proxy, or gateway-tier MCPs, and cannot be dialled back. Ten shipped entries live here (see below). |
| proxied | `proxied` (or the configured proxied network name, `mcp_proxied_network`, default `mcp-proxied-egress-net`) | `mcp-proxied-egress-net` (`internal: true`, **no NAT**) | `egress-proxy`, proxied-tier MCPs — **not** the app | No direct outbound route at all. The only path out is the allowlisting Squid proxy (`egress-proxy:3128`): CONNECT tunneling to allowlisted destinations on port 443 only, default-deny (403), never TLS interception. Two shipped entries live here (`github`, `youtube-transcript`). |

- The `socket-proxy` sits on **no** tier network: it lives only on the
  dedicated internal `docker-api` network, shared with the app, so MCPs on
  any tier -- and `db`/`clickhouse`/`egress-proxy` -- cannot reach the Docker
  daemon proxy. `db`/`clickhouse` stay off every tier. No
  compose service attaches to the open egress network (the app must not),
  and Compose does not create unattached networks, so the gateway runtime
  creates `mcp-egress-net` on demand at the first open-egress launch. The
  proxied network is created by Compose (the `egress-proxy` service
  attaches to it), and the runtime's `ensure_network` also creates it —
  with `--internal` — on demand if missing, matching the compose
  declaration either way.
- Backward compatibility: every pre-T24b literal (unset, `none`, the gateway
  network name, `egress`, the configured `mcp_egress_network` name)
  resolves exactly as it did before — `egress` keeps its T24a open-NAT
  meaning, so stored rows and `container_json` snapshots behave as they did
  under T24a. Only an explicit `network: proxied` puts an entry on the
  internal network, and a snapshot can never widen into a different tier
  (`none`/legacy names such as `bridge`/`host` clamp to `none`). Live
  catalog rows in an existing database are Postgres-authoritative: shipped
  YAML re-tiering takes effect for a deployment when its catalog rows are
  updated/reconciled, under the usual catalog-change approval. Deploy-time
  reconciliation for the proxied entries also needs their instance
  env checked: any operator-set `HTTP_PROXY`/`HTTPS_PROXY` on those rows is
  ignored at launch (see below), not honored.
- Assigning a new MCP: pick `none` for local-only stdio. Pick `proxied`
  only when the container's upstreams are a fixed, enumerable set of HTTPS
  hosts **and** its HTTP client is **proven** to honor
  `HTTP_PROXY`/`HTTPS_PROXY` in its shipped source (the actual client
  construction site audited at the pinned image vintage -- a bare client
  construction with no env-disabling, or explicit proxy-env wiring;
  library-default inference alone is not proof) - then add the
  destinations to the proxy allowlist (below) before relying on it.
  "Likely" cooperation is a candidate pending proof, not eligibility:
  such entries stay on the open tier. Pick `egress` (open) when the
  container only dials out but cannot be allowlisted (arbitrary-fetch
  class), is not proven proxy-aware, or is only a likely candidate; its
  YAML comment must state the reason. The gateway tier is only for MCPs the app must reach (http
  transport — which therefore cannot use `egress` or `proxied`) or whose
  need is genuinely unknown. Unknown stays on the gateway tier rather than
  being guessed into isolation; re-tier explicitly in the catalog entry
  (with a comment) once the need is known.

### Egress proxy and allowlist (T24b)

Proxied-tier containers get `HTTP_PROXY`/`HTTPS_PROXY` (plus lowercase
twins) pointing at `http://egress-proxy:3128` and a loopback `NO_PROXY`
injected at launch by the gateway, delivered through the same env-file
mechanism as every other container env var. Operator- or instance-set
proxy vars on this tier are **overridden with a warning log** — a
different proxy would bypass the allowlist, and none would strand the MCP
with no route out. Clients that ignore proxy env vars fail closed on the
internal network (no NAT route), which is why migration requires proof
in the shipped source that the client honors them at the pinned image
vintage; that is also why entries proven or suspected not to (browser
automation, raw WebSocket clients, native-protocol drivers) -- and
entries merely likely to honor them -- stay on the open tier instead of
being silently broken.

The allowlist lives in `docker/egress-proxy/squid.conf` (mounted read-only
into the `egress-proxy` service): one `acl allowed_destinations dstdomain`
line per proven destination, grouped under its entry comment, with
CONNECT restricted to port 443 and a final `http_access deny all`. To
extend it: inventory the entry's destinations first (fixed hosts and ports
only — plain-HTTP or non-443 ports need an explicit justification comment
in the config), add the ACL lines, then restart/reload the proxy at deploy
time (`docker compose restart egress-proxy` — a separate approval step,
like any stack change). Rotating the proxy image pin is the usual
supply-chain procedure: re-probe the `ubuntu/squid` digest, update
`compose.yaml`, and verify the service answers on 3128 from the proxied
network before relying on proxied-tier MCPs. Until a live smoke matrix is
run at deploy (one tool call per proxied entry plus one denied-destination
check per entry), treat proxied-tier connectivity as config-verified only.
## Docker access

The shipped compose stack never mounts the raw Docker socket into the app. A
`socket-proxy` service holds it and allow-lists only the API sections the
gateway needs: containers, images, networks, volumes, and info — plus
`ATTACH=1`, so stdio MCPs can attach to their container's stdin/stdout
(`docker run -i` semantics). The gateway reaches it at
`DOCKER_HOST=tcp://socket-proxy:2375`, over a dedicated internal
`docker-api` network shared only by the app and the proxy. The proxy is a
replaceable seam with a documented contract: see
[Docker API proxy](../operations/docker-api-proxy.md) for the API surface it
must implement, the security requirements for a replacement, and how to
validate one.

Local Unix sockets and Windows named pipes still work for bare-metal runs.

## Trusted CAs

Trusted CA certificates are stored in the database and written to a bundle at
startup. The bundle is shared with MCP containers through the
`mcp-gateway-ca` named volume (mounted at `/etc/mcp-gateway`). HTTP MCP
connections use the bundle when verifying TLS. The gateway's own OIDC discovery,
token exchange, userinfo and JWKS requests use it too, so a private CA only
needs to be added once.

## Secrets

- Never commit `.env`, `MCP_GATEWAY_DATABASE_URL`, `MCP_GATEWAY_MASTER_KEY`,
  or real credentials.
- Store credentials as encrypted, write-only secrets in
  **Settings → Security & approvals**.
- Declare MCP credential fields as **Secret** in the catalog; enter the actual
  values when creating the MCP. Secret env values are sealed at rest in
  Postgres with the same envelope encryption as Settings secrets (same
  bootstrap master key); non-secret env values stay plaintext, and the
  stored container snapshot masks every env value, declared secret or not.
- Documentation must use placeholders such as `<catalog env>` or
  `<data volume token>` — never real tokens.

## See also

- [Users, groups & workspace sharing](users-groups-sharing.md) — identities,
  teams, and role-based workspace access
- [HITL approvals](approvals.md) — human-in-the-loop tool approval
- [Agent authentication](../agent-auth.md) — API keys and OIDC
- [Operations → Configuration](../operations/configuration.md) — security-related settings