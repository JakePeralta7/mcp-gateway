---
title: "MCP catalog"
section: "MCP catalog"
order: 17
---

# MCP catalog

Catalog entries are stored in Postgres and managed through
`/api/admin/mcp-catalog`. Under **MCPs → Catalog** everyone can browse the
catalog; superadmins can also add an MCP to a workspace and manage entries
(Create/Edit/Delete/Reload, with the catalog revision badge) right there,
performing the same operations as the API. The YAML files shipped in
`src/mcp_gateway/mcps/catalog_data/*.yaml` are presets: they seed a fresh
database once on first boot. After that the database is the source of truth —
editing a YAML file does not overwrite an existing entry. Deleting a seeded
entry leaves a tombstone so it stays deleted across restarts and upgrades.

Changes are validated, audited, and hot-reloaded across replicas over Postgres
`LISTEN/NOTIFY`. Existing MCPs pick up catalog changes on the next manager
reconcile; no app restart is required.

## Catalog revisions: stage, preflight, promote, rollback

Startup catalog sync no longer writes shipped YAML straight into the live
catalog. Every startup, the gateway resolves the catalog (the same seed-once
resolution as before: tombstoned keys stay deleted, untouched builtin rows
follow the shipped preset, drifted/custom rows are preserved) and, when its
content hash differs from the latest revision, captures an immutable
revision — full snapshot, hash, source (`startup-sync`), and the preflight
result — in `mcp_catalog_revisions`. Retention is finite (DP8): the
promoted revision plus the newest `catalog_revision_retention` eligible
revisions are kept (default 5; 0 = keep all). Eligible means superseded
or rejected — those beyond the window are trimmed on
promotion/rollback and at startup-sync capture (trimmed ids/states are
logged). The promoted revision, the one-step-rollback revision, the
latest revision, **staged revisions (never trimmed — they are operator
work product awaiting a promotion decision)** and any revision with an
in-flight HITL re-check are always kept.
Snapshots are small JSONB documents per catalog change, not per boot: an
unchanged catalog captures nothing. See the persisted-adoption checklist
in [Database](../operations/database.md#persisted-adoption-checklist-finite-retention-defaults)
for existing deployments.

Lifecycle:

1. **Stage** — startup sync captures the resolved catalog. On an existing
   deployment this is all that happens: live `mcp_catalog_entries` rows keep
   serving the promoted revision, untouched.
2. **Preflight** — before anything is applied, every snapshot entry is
   validated with the existing write-path validators (`CatalogEntryModel`
   schema shared by YAML, the admin API and DB rows; network-tier rules
   including proxied-tier env sanity; the T21a digest-pin rule —
   explicit tag + `@sha256:` pin — for shipped/builtin entries; env
   reference sanity). The preflight also records a diff vs the currently
   promoted revision (added/removed keys, field-level
   image/network/command changes, env additions/removals/changes by name)
   and a **HITL-impact list**: MCPs changed or removed by the snapshot that
   hold `requires_hitl` grants (whole-tool and class grants) are listed so
   operators see HITL coverage impact before promoting. The post-promotion
   re-check (next section) verifies that impact against the new tool lists
   once the promotion has relaunched.
   A failing preflight marks the revision `rejected` with reasons, leaves
   live rows untouched, and surfaces the error (startup logs it; promote
   returns `422` with the reasons) — there is no partial apply.
3. **Promote** — `POST /api/admin/mcp-catalog/revisions/{id}/promote`
   re-runs preflight, applies the snapshot through the existing catalog
   row paths (upserts; removals tombstone the row, and MCPs whose entry
   disappears fall back to their stored `container_json` snapshot via the
   manager's existing orphan path), moves the promoted pointer, bumps the
   catalog revision (cross-replica `LISTEN/NOTIFY` reload), and ticks the
   manager so affected instances reconcile/restart with the new launch
   specs. The previous promoted revision is recorded on the pointer.
4. **Rollback** — `POST /api/admin/mcp-catalog/revisions/rollback`
   promotes the previous revision (re-applying its snapshot, same
   preflight/apply path). The pointer pair swaps, so a second rollback
   toggles forward again.

### Post-promotion HITL re-check (T25b)

Promotion applies the snapshot first, so the re-check is **detection and
operator guidance, not a promotion gate**: it runs after the applied
catalog has relaunched affected MCPs and reports what changed in their
tool lists relative to HITL-relevant grants. Blocking promotion on the
findings would need a pre-launch tools dry-run design; that is a noted
follow-up, not part of this lifecycle.

How it works:

- **Capture (before apply).** Inside the promote transaction, before the
  snapshot is applied, the gateway captures for every affected MCP (an
  `Mcp` row whose catalog key the diff adds, removes, or changes) its
  running tool name-to-class map from the manager handle on this replica
  (T17 classification from the finalized tool annotations), plus a
  snapshot of all of that MCP's policy grants. The capture is persisted
  in the revision's re-check report (`hitl_recheck_report`, status
  `pending`) in the same transaction. A handle that is not running or
  not connected on this replica is recorded as unavailable with a
  reason — never as an empty tool list.
- **Completion (after reconcile settles).** The promote/rollback API
  then ticks the manager and polls the affected handles synchronously
  for a short bound; handles still reconnecting continue in a
  background follow-up (also bounded). Each MCP is compared pre- vs
  post-promotion only when both maps are available. Findings per MCP:
  tools removed/renamed that exact-name `requires_hitl` grants referenced
  (the grant is silently dead); class-grant coverage changes (per-class
  tool counts under class grants, including `requires_hitl` class
  grants); and newly appearing tools that now match an existing
  wildcard, class, or exact grant (coverage widened by an upstream
  change), plus any tool whose class changed. The overall status is
  `complete` only when every affected MCP was compared, `unavailable`
  when at least one could not be (per-MCP reasons say why, e.g. owned by
  another replica, never launched, or still reconnecting at the bound),
  and `pending` until then. Promote/rollback responses include the
  re-check outcome when it settles synchronously, else `pending`.
- **Reads.** Revision `GET` list/detail include the re-check status,
  timestamp, and report. Detail also recomputes the snapshot diff
  against the **current** promoted pointer on read (fresh `diff` field),
  while the stage-time preflight record (stored diff, errors, HITL
  impact) is retained unchanged inside `preflight`. Reads never write.
- **Multi-replica note.** Captures and post-promotion reads come from
  the replica that served the promote. MCPs owned by other replicas read
  as unavailable with that reason rather than comparing across replicas;
  their owners reconcile from the catalog `NOTIFY` as usual.

#### Promotion checklist

1. **Review before promoting:** open the staged revision and check its
   diff vs the current promoted revision and the stage-time HITL-impact
   list (which MCPs with `requires_hitl` grants change).
2. **Promote** with the current `expected_revision` (and
   `expected_promoted_revision_id` from the loaded list). A `409` means
   someone else promoted first — reload and re-review before retrying.
3. **Wait for the re-check** in the promote response or the revision
   detail (`hitl_recheck_status`): `pending` means affected MCPs are
   still relaunching; `unavailable` needs step 5.
4. **Act on findings** (per affected MCP):
   - *Dead HITL grants* (tool removed/renamed): update the policy —
     repoint the grant at the new tool name or remove it — or roll back
     if the removal was not intended.
   - *New tools under existing grants*: decide whether the widened
     coverage is acceptable; otherwise tighten the grant (exact tool or
     narrower class) or roll back.
   - *Class-coverage growth*: a class grant (especially a HITL class
     grant) now covers more destructive/write tools; confirm that is
     intended or narrow the grant.
5. **Unavailable:** check the MCP is enabled, launched, and owned by the
   replica you promoted on (or promote/roll back from the owning
   replica). The finding set for that MCP is explicitly not evidence of
   "no change" — treat it as unchecked until a compared capture exists.
6. **Roll back** (`POST .../revisions/rollback`, or the UI button) if
   the promotion or an unfixable finding should not stand. Rollback runs
   the identical capture-and-re-check cycle in the other direction.

#### Operator UI

Superadmins get **MCPs → Revisions** (`/mcps/revisions`): a revision
list (state, short content hash, source, created/promoted times, current
and previous pointer badges, re-check status), a detail view (fresh diff
vs the current promoted revision, stage-time preflight and HITL impact,
and the per-MCP re-check report), and **Promote revision** / **Roll
back** actions. Promote is disabled on the already-promoted revision
(with the reason shown); rollback is disabled when there is no previous
promoted revision. Both send the loaded `expected_revision` and
`expected_promoted_revision_id`; a `409` conflict surfaces as an error
and refreshes the loaded state. Cookie + CSRF handling is the existing
admin client.
Startup semantics:

- **Fresh install** (no catalog rows, no MCP rows): the first captured
  revision is preflighted and auto-promoted — the historical seed-once
  behavior, end to end.
- **Existing deployment, changed catalog**: staged only. Live rows and
  running MCPs are untouched until an explicit promote.
- **Unchanged catalog**: no new revision, no restarts beyond today's
  reconcile behavior.

Pointer and concurrency: the single promoted-revision pointer
(`promoted_revision_id` / `previous_promoted_revision_id`) lives on the
`catalog_state` singleton row (id=1) — the same row every catalog write
locks with `SELECT ... FOR UPDATE` via `db.revisioned.lock_revision`
(the codebase's singleton pattern, cf. `setup_state`, `config_state`).
Promote/rollback check `expected_revision` (and optionally
`expected_promoted_revision_id`) under that lock; every pointer move bumps
the catalog revision in the same transaction, so two concurrent promotes
from the same expectation cannot both win — the loser gets `409` and
applies nothing. Revision states are `staged`, `promoted`, `rejected`,
and `superseded` (a formerly promoted revision replaced by a newer one;
superseded revisions remain promotable, which is what rollback uses).

Admin catalog CRUD (`POST/PUT/DELETE /api/admin/mcp-catalog`) is unchanged
and remains immediate — it is an explicit operator write, validated and
audited as before. Such edits join the next startup-sync resolution; they
do not move the promoted pointer by themselves.

> **Deploy step - first deploy after T25a/T25b (approved-deploy checklist):**
> existing deployments stage the shipped catalog as a new revision on
> first boot after upgrade and **require an operator promote** before it
> goes live. The migration itself is expand-only and captures nothing;
> the staged revision appears via startup sync (`GET
> /api/admin/mcp-catalog/revisions`), its preflight diff vs the live
> catalog is on the revision detail, and it must be promoted explicitly
> (`POST .../revisions/{id}/promote` with the current `expected_revision`).
> Deploying the new image alone changes nothing live — verify the staged
> revision, review its diff/HITL impact, then promote (or leave it staged
> and keep serving the current catalog; rollback to the pre-T25a behavior
> is simply never promoting). Deploying T25b (migration `0007`) is
> likewise expand-only: it adds the re-check columns, and revisions
> promoted before `0007` are marked re-check `unavailable` with that
> reason (never a silent pending). Promotions after the upgrade capture
> pre-promotion tool lists, so follow the promotion checklist above and
> review the re-check report after every promote.

## Rules

- Keys must be 2–100 lowercase letters, digits, hyphens or underscores and start
  with a letter or digit. A key is immutable after creation.
- Unknown fields are rejected (`extra="forbid"`).
- A `secret` env var may not declare a `default`.
- `transport: http` requires `container_port`.
- `network` selects exactly one tier (see
  [Security → Network tiers](../security/index.md)): unset
  (stdio) or `none` launches with `--network none`; `egress` (or the
  configured `mcp_egress_network` name) joins the open egress network
  (NAT, app not attached); `proxied` (or the configured
  `mcp_proxied_network` name) joins the internal proxied network (no NAT;
  outbound only through the `egress-proxy` allowlist); the configured
  gateway network (`mcp_gateway_network`) joins the gateway tier shared
  with the app. For `stdio` entries unset/`none` means no network — use
  `proxied` for allowlistable HTTPS upstreams, `egress` for other
  outbound-only MCPs. For `http` entries an unset network joins the
  gateway tier and both egress tiers are rejected (the app must reach
  the container). `host`, `bridge`, `default`, infrastructure networks,
  and arbitrary names are rejected. All pre-T24b literals resolve exactly
  as before (including T24a's open `egress`).
- Env var names must be unique and non-blank. `${VAR}` references in env
  values resolve only against the MCP's own env vars — never the gateway
  process environment.
- An entry can't be deleted while an MCP still references its key.
- Invalid shipped YAML files are logged and skipped during seeding; one bad file
  cannot stop startup.

## Fields

| Field | Meaning |
| --- | --- |
| `key` | Stable catalog identifier (filename stem for shipped presets) |
| `name` | Display name |
| `description` | Short description shown in the UI |
| `image` | Container image (digest-pinned `repo:tag@sha256:...`; `:latest` only via test allowlist) |
| `command` | Override the image command |
| `env` | Environment variables: `name`, `description`, `required`, `default`, `secret` |
| `persistent` + `data_path` | Mount a named data volume |
| `tool_annotations` | Default read-only / idempotent hints per tool |
| `transport` | `stdio` (default) or `http` |
| `container_port` | Required for `http` |
| `path` | HTTP path of the MCP endpoint |
| `publish` | Publish the port to the host (stdio-host gateways) |
| `network` | Tier: unset/`none` (no network), `egress` (open), `proxied` (internal, allowlisted), or the configured gateway network name only |
| `headers` | HTTP headers, with `${ENV_VAR}` interpolation |

The admin API also returns `source` (`builtin` or `custom`), `seed_hash`,
`drifted`, `revision`, `updated_at`, and `updated_by`. These are read-only (a GET
response can be sent back to `PUT` unchanged) and are shown as builtin/custom,
drift and seed badges in the catalog browser.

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
# network: none  # tiers: none (default stdio) | egress | proxied | gateway network name
headers:
  X-Custom-Header: "value"
```

`secret: true` declares that an env var is a credential. It never supplies the
credential itself — values are entered when an MCP is created and are stored on
that MCP, not in the catalog. Never commit real tokens to docs or YAML.

## Images and updates

Digest pinning is mandatory for shipped catalog presets: every `image:` in
`catalog_data/*.yaml` carries an explicit tag and a `@sha256:<digest>` pin
(`repo:tag@sha256:...`), enforced by `tests/static/test_catalog_hardening.py`
so a registry tag move can never silently change what the gateway launches.
A floating `:latest` tag is allowed only for entries in that test's explicit
allowlist, each with a stated reason — a new or retagged entry that floats on
`:latest` without an allowlist entry fails the static suite. `clickhouse` and
`github` pin version tags; allowlisted entries keep their `:latest` track but
launch the pinned digest until a deliberate bump refreshes it. The default
pull policy is `missing`, so an existing image is not re-pulled — to bump,
remove the local image or change `docker_default_pull_policy` in **Settings**.

## Adding an entry

Superadmins manage entries in **MCPs → Catalog** (**New entry**, **Edit**,
**Delete**, **Reload**) or through the admin API (see [API](#api)). Header
values can be literal credentials: the entry editor masks them by default, and
they are never logged.

1. Create an entry with a unique key, name, description, image, and command.
2. Declare every env var, marking credentials as `secret` with no `default`.
3. Set `network` to the entry's tier: `proxied` for stdio MCPs with fixed
   enumerable HTTPS upstreams and a client **proven** in shipped source
   to honor proxy env (add the hosts to
   `docker/egress-proxy/squid.conf` first), `egress` for other stdio
   MCPs that only dial out (arbitrary fetch, operator LAN/host upstream,
   or not proven proxy-aware — state why in the YAML comment),
   unset/`none` for local-only stdio, and the gateway network name only
   when the app must reach the container (http) or the need is unknown.
4. The entry is live in all replicas immediately over `LISTEN/NOTIFY`.
5. As a superadmin, click **Add MCP** in **MCPs → Catalog** to create an MCP
   from it.

To add a shipped preset for a *new* key, add a YAML file under
`catalog_data/` and rebuild/restart. Startup sync stages the resolved
catalog as a new revision (see [Catalog revisions](#catalog-revisions-stage-preflight-promote-rollback)
below) — it goes live only on promote, except on a fresh install. Presets
for keys already in the database apply on promote only when the row is
untouched; customized (`drifted`) rows are preserved. The API response
marks edited built-ins as `drifted: true`.

## ClickHouse preset

The shipped `clickhouse` preset runs
`ghcr.io/jakeperalta7/clickhouse-mcp:0.1.0` (digest-pinned) over stdio. It
connects with `CLICKHOUSE_HOST` and `CLICKHOUSE_USER` (plus an optional
secret `CLICKHOUSE_PASSWORD`); `CLICKHOUSE_PORT`, `CLICKHOUSE_SECURE`,
`CLICKHOUSE_VERIFY`, `CLICKHOUSE_TIMEOUT` and `CLICKHOUSE_MAX_ROWS` tune
the connection and cap result sizes. `CLICKHOUSE_ALLOW_WRITE_ACCESS`
defaults to `"false"` in the catalog.

There is deliberately no `CLICKHOUSE_DATABASE` setting: `database` is a
required argument on `list_tables`, `describe_table` and `execute_sql`, so one
MCP can serve many databases without reconnecting. Names must be simple
identifiers (letters, digits and underscores, starting with a letter or
underscore, at most 128 characters); quoted, dotted or Unicode names are
rejected.

`execute_sql` is only registered when `CLICKHOUSE_ALLOW_WRITE_ACCESS=true`
(the catalog default is `"false"`, which also forces read-only query
settings); when enabled it accepts full SQL, including DDL and DML. Access
control lives in ClickHouse, not in the MCP server or the env flag: connect
with a dedicated least-privilege user (SELECT-only grants and a restricted
profile when writes are off) — that user/profile is the real boundary
(D4) — and treat `CLICKHOUSE_MAX_ROWS` and `CLICKHOUSE_TIMEOUT` as
guardrails rather than a permission boundary. Like other shipped presets,
this entry is inserted on startup if its key has never existed in this
database; an existing
`clickhouse` row is never overwritten, and a deleted one stays deleted via its
tombstone.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/mcp-catalog` | List entries plus global revision |
| `POST` | `/api/admin/mcp-catalog` | Create an entry |
| `PUT` | `/api/admin/mcp-catalog/{key}` | Update an entry |
| `DELETE` | `/api/admin/mcp-catalog/{key}` | Tombstone an entry |
| `POST` | `/api/admin/mcp-catalog/reload` | Reload the in-process snapshot |
| `GET` | `/api/admin/mcp-catalog/revisions` | List revisions plus promoted/previous pointer and re-check status/report |
| `GET` | `/api/admin/mcp-catalog/revisions/{id}` | Snapshot + stage-time preflight (errors, stored diff, HITL impact), fresh diff vs current promoted pointer, re-check report |
| `POST` | `/api/admin/mcp-catalog/revisions/{id}/promote` | Preflight, capture pre-promotion tools, apply snapshot, move pointer, tick + settle re-check |
| `POST` | `/api/admin/mcp-catalog/revisions/rollback` | Promote the previous promoted revision (same capture/re-check cycle) |

Mutations require an `expected_revision` query parameter. A mismatch
returns `409` so two admins cannot silently overwrite each other. Reads for
adding MCPs remain at `/api/admin/mcps/catalog`.

## See also

- [Transports](transports.md) — stdio vs http, addressing, env delivery
- [Lifecycle](lifecycle.md) — preflight, test, reconnect, pull, logs, events
- [Architecture → Connections](../architecture/connections.md)
