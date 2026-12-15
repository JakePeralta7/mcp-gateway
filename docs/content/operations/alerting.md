---
title: "Alerting and runbooks"
section: "Operations"
order: 29
---

# Alerting and runbooks

## What this repo ships (and what it does not)

mcp-gateway ships **no Prometheus/Alertmanager deployment and no
monitoring profile** (fleet ruling DP9). This page is a docs-only set
of Prometheus alert rules and runbooks for an operator-provided
Prometheus/Alertmanager, if one exists. Copy the rules below into
your own monitoring; nothing here adds instrumentation, exporters, or
code to mcp-gateway, and no rule depends on new gateway
instrumentation (the readiness rule uses an existing endpoint via an
optional operator prober, described below). The series semantics are
the ones the existing `/metrics` endpoint already serves — see
[Observability](observability.md#prometheus-metrics).

Several rules below (the audit-spool age/pending/write-failure and
replay-failure rules, thresholds included) supersede the snippet that
used to live in [Observability](observability.md); that page now
points here. Alert names gained a `Gateway` prefix so they stay
recognizable in a shared Alertmanager.

## Scrape shape

Point your scraper at the existing unauthenticated metrics endpoint:

```yaml
scrape_configs:
  - job_name: "mcp-gateway"
    metrics_path: "/metrics"
    static_configs:
      - targets: ["<gateway-host>:8001"]  # replace with your deployment's address
```

`<gateway-host>:8001` is the host-published port of the shipped
Compose stack (`8001` → container `8000`); a bare-metal deployment
uses its own bind instead. Scrape **one target per replica**: spool
gauges, MCP status, and notifier health are per-replica series, and
the `instance` label is what tells their alerts apart. `/metrics` is
unauthenticated and reveals process and usage metadata; restrict it
at your proxy or firewall so only your scraper can reach it. The
shipped Compose stack publishes the app port on all host interfaces
deliberately (LAN-direct); do not expose it beyond a trusted LAN.

Optionally, for the readiness rule below, add an HTTP prober (for
example a blackbox exporter module) that requests `GET /readyz` and
exposes `probe_success`. The gateway exposes no native readiness
series on `/metrics`; the prober job name used by the rule is
`mcp-gateway-readyz`, path `/readyz`. Without a prober, skip that one
rule — a database or manager outage is then only visible indirectly
(see [Known signal gaps](#known-signal-gaps)).

## Alert rules

Starting thresholds. Adjust `for:` durations and thresholds to your
tolerances (for example `audit_spool_max_mb` or `hitl_timeout_seconds`
if you changed them from the defaults); the signals themselves are
fixed by the code. The YAML comments record the label math each
expression relies on — keep them when you copy: most defects in rules
like these are vector-matching mismatches between label sets, and an
`and` over mismatched labels silently never fires.

```yaml
groups:
  - name: mcp-gateway
    interval: 30s
    rules:
      # Several consecutive missed scrapes (rule interval 30s over a typical
      # 15-60s scrape interval), not one transient failure. This rule can
      # only fire if the job is configured and was reachable before; a
      # never-configured job is invisible to it.
      - alert: GatewayScrapeDown
        expr: up{job="mcp-gateway"} == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "Gateway is not scrapeable"
          description: "Prometheus cannot scrape job mcp-gateway (/metrics) for over 2m. The gateway process may be down, or the scrape path may be unreachable."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayscrapedown"

      # Only fires with an operator HTTP prober on /readyz (see above); there
      # is no native readiness series. 2m matches the scrape rule: a few
      # consecutive failed probes, not one.
      - alert: GatewayReadinessUnavailable
        expr: probe_success{job="mcp-gateway-readyz"} == 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "Gateway reports not ready"
          description: "/readyz is returning not_ready: the database, MCP manager, or ClickHouse audit writer leg is unavailable. See checks and reason in the /readyz body."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayreadinessunavailable"

      # Fleet tool-call error symptom. Numerator: calls the downstream
      # answered with an error, plus calls that never reached a connected
      # MCP (status is ok|denied|error|unavailable). Denied calls are
      # excluded from BOTH sides: a policy/HITL deny is the gateway working
      # as configured, not execution ill-health. Both sums carry no labels,
      # so the `and` volume guard matches on the empty label set. The
      # denominator is a superset of the numerator, so dividing is safe
      # whenever the numerator exists; with no executed calls in the window
      # there is no series and the rule stays inactive. The volume guard
      # (>= 20 executed calls in 5m) keeps a near-idle deployment from
      # firing on one failed call out of one.
      - alert: GatewayToolErrorRateHigh
        expr: sum(rate(gateway_tool_call_total{status=~"error|unavailable"}[5m])) / sum(rate(gateway_tool_call_total{status=~"ok|error|unavailable"}[5m])) > 0.05 and sum(increase(gateway_tool_call_total{status=~"ok|error|unavailable"}[5m])) >= 20
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Gateway tool-call error rate above 5%"
          description: "Over 5% of executed tool calls are error/unavailable for over 5m (at least 20 executed calls in the window). Group the counter by mcp and tool to localize."
          runbook: "docs/content/operations/alerting.md#runbook-gatewaytoolerrorratehigh"

      # Per-MCP companion at a high threshold, so one broken MCP pages
      # without a fleet-wide incident. sum by (workspace, mcp) drops
      # job/instance/tool/status from both sides, leaving exactly
      # {workspace, mcp} on each side of the division and of the
      # `and on (...)` guard, so the vector matching is exact.
      # Cardinality stays bounded by the catalog (workspaces x MCPs),
      # never by tool or traffic.
      - alert: GatewayMcpErrorRateHigh
        expr: sum by (workspace, mcp) (rate(gateway_tool_call_total{status=~"error|unavailable"}[5m])) / sum by (workspace, mcp) (rate(gateway_tool_call_total{status=~"ok|error|unavailable"}[5m])) > 0.25 and on (workspace, mcp) sum by (workspace, mcp) (increase(gateway_tool_call_total{status=~"ok|error|unavailable"}[5m])) >= 20
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Tool-call error rate above 25% for one MCP"
          description: "Over 25% of executed calls to MCP {{ $labels.mcp }} in workspace {{ $labels.workspace }} are error/unavailable (at least 20 executed calls in the window)."
          runbook: "docs/content/operations/alerting.md#runbook-gatewaymcperrorratehigh"

      # Connection-state symptom: gateway_mcp_status is 1 connected,
      # 0 stopped (deliberate), -1 error. Only the error state alerts.
      # The manager retries failed connects with exponential backoff
      # capped at 60s, so 5m continuously in error is a persistent
      # failure loop, not one retry cycle.
      - alert: GatewayMcpStatusError
        expr: gateway_mcp_status < 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "MCP {{ $labels.mcp }} reports error state"
          description: "MCP {{ $labels.mcp }} in workspace {{ $labels.workspace }} has been in gateway_mcp_status error (-1) for over 5m."
          runbook: "docs/content/operations/alerting.md#runbook-gatewaymcpstatuserror"

      # Audit spool age, primary spool signal (thresholds carried over
      # from the previous observability.md snippet). The relay ticks
      # every 30s and drains within a tick of ClickHouse recovery, so
      # 120s = 4 missed ticks and 600s = 20 missed ticks. Unlabeled
      # per-replica gauges: no aggregation, each replica alerts on its
      # own series (instance label distinguishes them).
      - alert: GatewayAuditSpoolOldestAgeWarning
        expr: gateway_audit_spool_oldest_age_seconds > 120
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Oldest spooled audit event is stuck ({{ $value }}s)"
          description: "Spool replay is not draining on this replica; check ClickHouse and spool metrics."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoololdestagewarning"

      - alert: GatewayAuditSpoolOldestAgeCritical
        expr: gateway_audit_spool_oldest_age_seconds > 600
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Oldest spooled audit event critically stuck ({{ $value }}s)"
          description: "Audit rows are invisible in the viewer until replay; the ClickHouse writer has not drained this replica's spool within 10m of the oldest row."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoololdestagecritical"

      # Backlog volume, secondary to age (traffic-dependent): a busy
      # gateway accumulates rows faster during an outage.
      - alert: GatewayAuditSpoolPendingWarning
        expr: gateway_audit_spool_size > 1000
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Audit spool backlog growing ({{ $value }} events pending)"
          description: "Over 1000 audit events are pending replay on this replica for over 5m."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolpendingwarning"

      - alert: GatewayAuditSpoolPendingCritical
        expr: gateway_audit_spool_size > 10000
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Audit spool backlog critical ({{ $value }} events pending)"
          description: "Over 10000 audit events are pending replay on this replica. Fix the ClickHouse writer; rows start being dropped at the spool cap."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolpendingcritical"

      # Byte pressure against the per-replica spool cap
      # (audit_spool_max_mb, default 100 MiB): 50 MiB is half the default
      # cap, an early warning before cap drops begin. Rescale with your
      # cap. Per-replica series, deliberately not summed: the alert must
      # name the replica whose spool is filling.
      - alert: GatewayAuditSpoolBytesHigh
        expr: gateway_audit_spool_bytes > 52428800
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Audit spool above 50 MiB on this replica ({{ $value }} bytes)"
          description: "Pending spool bytes exceed half the default 100 MiB per-replica cap for over 5m. Rescale if audit_spool_max_mb differs."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolbyteshigh"

      # Any failed append loses its row outright (it is never reported
      # as spooled), so this fires immediately, no `for:`.
      - alert: GatewayAuditSpoolWriteFailures
        expr: increase(gateway_audit_spool_write_failures_total[5m]) > 0
        for: 0m
        labels:
          severity: warning
        annotations:
          summary: "Audit spool writes failing; rows are being lost"
          description: "gateway_audit_spool_write_failures_total increased in the last 5m: spooled audit rows could not be persisted and are lost."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolwritefailures"

      # Retries run once per 30s tick and a poison row quarantines after
      # 5 attempts, so repeated failures at this volume mean
      # ClickHouse/schema trouble, not a transient blip or one poison row.
      - alert: GatewayAuditSpoolReplayFailures
        expr: increase(gateway_audit_spool_replay_failure_total[5m]) > 50
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Audit spool replay failing repeatedly"
          description: "More than 50 spool replay insert attempts failed in 5m on this replica. The ClickHouse writer is reachable at best intermittently, or rejecting inserts."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolreplayfailures"

      # Cap enforcement dropped audit rows: permanent loss, fires
      # immediately. `or` (not `+`) so either counter alone can fire
      # the alert, including on a replica whose build predates one of
      # the series. Both counters carry the same per-instance labels,
      # so when both move the alert still fires once per replica.
      # .dead rows are quarantined poison rows sacrificed first; active
      # rows dropped here are real audit history.
      - alert: GatewayAuditSpoolRowsDropped
        expr: increase(gateway_audit_spool_dropped_total[5m]) > 0 or increase(gateway_audit_spool_dead_dropped_total[5m]) > 0
        for: 0m
        labels:
          severity: critical
        annotations:
          summary: "Audit spool rows dropped at the byte cap"
          description: "gateway_audit_spool_dropped_total or gateway_audit_spool_dead_dropped_total increased: the spool cap dropped the oldest rows. That audit history is permanently lost."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditspoolrowsdropped"

      # Schema type drift at the last schema ensure: writes spool until
      # an operator fixes the column type AND restarts the gateway
      # (drift is rechecked only at startup ensure, so this gauge stays
      # latched until then). 5m absorbs a startup transient.
      - alert: GatewayAuditSchemaDrift
        expr: gateway_audit_schema_drift_issues > 0
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "ClickHouse audit schema drift detected"
          description: "gateway_audit_schema_drift_issues > 0: a column type mismatch is spooling audit writes until the type is fixed and the gateway restarted."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayauditschemadrift"

      # Postgres LISTEN health per channel. Degraded is warning, not
      # critical: every notifier has a polling fallback (config/catalog
      # revision polls, the 1s HITL poll, the 30s grant-cache TTL), so
      # convergence is delayed, not broken. Reconnect backoff caps at
      # 30s, so 2m continuously at 0 is a persistent LISTEN outage, not
      # a reconnect transient.
      - alert: GatewayNotifierUnhealthy
        expr: gateway_notifier_healthy == 0
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Gateway notifier unhealthy on channel {{ $labels.channel }}"
          description: "gateway_notifier_healthy == 0 for channel {{ $labels.channel }} on this replica for over 2m. Polling fallbacks still converge, but LISTEN wakeups are down."
          runbook: "docs/content/operations/alerting.md#runbook-gatewaynotifierunhealthy"

      # Approvals expiring undecided at volume. A single timeout is a
      # slow human (default hitl_timeout_seconds is 300s); ten in 10m
      # sustained means approvers are not seeing or not able to answer
      # the queue. There is no pending-approvals gauge, so this counts
      # completed timeouts only (see Known signal gaps).
      - alert: GatewayHitlApprovalTimeouts
        expr: sum(increase(gateway_hitl_approval_total{status=~"timeout|expired"}[10m])) >= 10
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "HITL approvals timing out at volume"
          description: "At least 10 HITL approvals expired/timed out undecided in 10m. Check whether approvers can see and answer the queue."
          runbook: "docs/content/operations/alerting.md#runbook-gatewayhitlapprovaltimeouts"
```

The `runbook:` annotations are repo-relative paths; rewrite them to
wherever you publish these docs internally if your Alertmanager needs
absolute URLs.

There is deliberately no per-tool error rule: it would multiply alert
series by catalog tooling, and the fleet + per-MCP rules above
localize to the failing MCP, after which grouping the counter by
`tool` (in the runbook checks) finds the tool. There is also
deliberately no latency rule; see [Known signal gaps](#known-signal-gaps).

## Shared checks

Defined once; the runbooks just refer to these. Placeholders:
`<gateway-host>` (your gateway host), `<clickhouse-host>` and
`<clickhouse-db>` (your ClickHouse HTTP endpoint and audit database;
the shipped stack defaults the database to `gateway`).

```bash
# Base URL of your deployment, no trailing slash. In PowerShell, set
# $env:GATEWAY_URL instead.
export GATEWAY_URL="http://<gateway-host>:8001"
export CLICKHOUSE_URL="http://<clickhouse-host>:8123"
export CLICKHOUSE_DB="<clickhouse-db>"

curl -fsS "$GATEWAY_URL/healthz"; echo
curl -sS "$GATEWAY_URL/readyz"; echo   # 200 {"status":"ready","checks":{...}} or 503 {"status":"not_ready","reason":...,"checks":{"database":...,"manager":...,"audit":...}}
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_(tool_call_total|mcp_status|audit_spool|audit_write_total|notifier_|hitl_approval_total|audit_schema_drift)'
docker compose ps
docker compose logs app --tail 100
```

`/healthz` is liveness only and stays `200` while dependencies are
down — it is deliberately not the readiness signal. `/readyz` reports
per-leg `checks` (`database`, `manager`, `audit`; each `ok` /
`unavailable` / `not_configured`) and a `reason` with precedence
`database_unavailable` > `manager_not_started` > `audit_unavailable`.
An `audit` leg of `not_configured` does not fail readiness.

ClickHouse reachability and the audit table (HTTP interface; add
`-u <user>:<password>` per your deployment's roles — see
[Database](database.md#least-privilege-clickhouse-roles)):

```bash
curl -fsS "$CLICKHOUSE_URL/ping"; echo
curl -sS -G "$CLICKHOUSE_URL/" --data-urlencode "database=$CLICKHOUSE_DB" --data-urlencode "query=SELECT count() FROM audit_logs"
docker compose logs clickhouse --tail 50
```

Spool files live in `audit_spool_dir` (default
`/var/lib/mcp-gateway/spool`, one file per replica). List sizes
only — spool rows can carry full tool arguments, so never print
spool bodies into tickets or chat:

```bash
docker compose exec app ls -lh /var/lib/mcp-gateway/spool
```

Logs are one JSON object per line (`timestamp`, `level`, `logger`,
`service`, `version`, `message`, plus caller fields such as
`approval_id`, `mcp_id`, `tool`). Grep by `message` value:

```bash
docker compose logs app --tail 500 | grep -E 'tool_call_error|tool_call_completed'
docker compose logs app --tail 500 | grep -E 'clickhouse_audit_spool_failed|audit_spool_write_failed|audit_spool_cap_dropped_oldest|audit_spool_dead_cap_dropped_oldest|clickhouse_audit_schema_drift'
docker compose logs app --tail 500 | grep -E 'hitl_timeout|hitl_expired|hitl_approval_created|hitl_mcp_unavailable'
```

(In PowerShell, pipe to `Select-String` with the same patterns
instead of `grep`.)

MCP container state is visible per MCP in the admin UI (container
logs) and via `GET /api/admin/mcps/{id}/container-logs`;
`POST /api/admin/mcps/{id}/reconnect` forces a reconnect cycle (see
[Operations](index.md#quick-reference)).

## Runbook: GatewayScrapeDown

**Symptom.** `up{job="mcp-gateway"} == 0` for over 2m: the gateway
process is down, stuck, or unreachable from the scraper. Note this
rule can only fire if the job is actually configured and was
reachable before; a never-configured job is invisible to it.

**Check.** From the scraper's host (not just anywhere):

```bash
curl -fsS "$GATEWAY_URL/metrics" | head -5
curl -fsS "$GATEWAY_URL/healthz"; echo
docker compose ps
docker compose logs app --tail 50
```

**Likely causes.** The `app` container stopped or is crash-looping
(a failed migration at startup exits the process); the scraper
target names the in-container port `8000` instead of the
host-published `8001`; proxy/firewall change in front of the app
port; host down. A `/metrics` 500 alone is unlikely: the endpoint
serves the registry directly and does not touch Postgres or
ClickHouse.

**Action.** Fix the reachability or restart the service
(`docker compose restart app` as a last resort after reading the
logs). If the container is crash-looping, read the last log lines
before restarting again — a loop usually means a deployment problem
(volume, database reachability, image), not runtime config content.

**Restore / escalate.** Restored when `up{job="mcp-gateway"}` is 1
again and `/healthz` and `/readyz` answer. Escalate outside the
gateway when the failure is the host, volume, or network path the
scraper uses.

## Runbook: GatewayReadinessUnavailable

**Symptom.** `/readyz` returns `503 not_ready` for over 2m, as seen
by the operator prober. The body's `checks` map names the leg:
`database` (`unavailable` = the bounded 2s ping timed out or errored,
`not_configured` = no engine was constructed), `manager`
(`unavailable` = MCP manager not started), `audit` (`unavailable` =
ClickHouse writer degraded/spooling, including schema drift) — and
`reason` applies the precedence `database_unavailable` >
`manager_not_started` > `audit_unavailable`. `/healthz` is liveness
only and stays `ok` throughout. If
[GatewayScrapeDown](#runbook-gatewayscrapedown) fires at the same
time, the process or scrape path is down and this rule is the same
outage from the prober's side. A database outage does **not** take
`/metrics` down, so without a prober this leg has no native
Prometheus signal (see [Known signal gaps](#known-signal-gaps)).

**Check.**

```bash
curl -sS "$GATEWAY_URL/readyz"; echo
curl -fsS "$GATEWAY_URL/healthz"; echo
docker compose ps
docker compose logs app --tail 50
docker compose logs db --tail 50
```

First confirm the prober itself is honest: probe `/readyz` by hand
from the prober's host. If the hand probe returns 200, the prober's
path (DNS, port, proxy) is the problem, not the gateway. While the
database leg is down, prober hits also land in
`gateway_http_requests_total{endpoint="/readyz",status="503"}`
(`/readyz` is not one of the excluded scrape prefixes), so that
series corroborates the outage; treat the readiness alert as
primary.

**Likely causes.** Postgres down, saturated, or unreachable from the
app (`database: unavailable`); manager not started or crashed during
lifespan (`manager: unavailable`); ClickHouse writer degraded or
schema drift blocking (`audit: unavailable` — see
[GatewayAuditSchemaDrift](#runbook-gatewayauditschemadrift));
database connection settings missing so no engine was built
(`database: not_configured`); pool exhaustion under load making the
2s probe time out; disk full on the database volume.

**Action.** Fix whichever leg `checks`/`reason` names. For
`database`, check Postgres health and free space first, then the app
logs for the `readyz database ping failed` line. Do not
restart-loop the app at a database outage — restarting the gateway
cannot fix Postgres.

**Restore / escalate.** Restored when `/readyz` returns 200 with
`database` and `manager` legs `ok` and the `audit` leg not
`unavailable`. Escalate to the database/host owner when Postgres is
reachable from nowhere, or to the ClickHouse owner when only the
`audit` leg fails.

## Runbook: GatewayToolErrorRateHigh

**Symptom.** Over 5% of executed tool calls (status `ok` in the
denominator; `denied` excluded from both sides) returned `error` or
`unavailable` over 5m, with at least 20 executed calls in the window.
`error` means the downstream tool answered with an error result or
the call raised; `unavailable` means the MCP was not connected when
the call arrived.

**Check.** Localize before touching anything: group the counter by
`mcp`, `tool`, and `status`, and read the failing MCP's state.

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_tool_call_total\{.*status="(error|unavailable)"' | head -30
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_mcp_status'
curl -sS "$GATEWAY_URL/readyz"; echo
docker compose logs app --tail 200 | grep -E 'tool_call_error|tool_call_completed'
```

**Likely causes.** One or more MCP containers down, crash-looping, or
returning tool errors (downstream outage, bad deploy, missing env);
the MCP runtime's Docker path failing (socket proxy down) so
containers cannot start; fleet-wide and simultaneous across MCPs
points at the gateway host or its container runtime rather than any
single MCP. A post-HITL-approval execution failure also lands here
as `error` (the approval itself succeeded).

**Action.** Fix the MCP the grouping names: read its container logs
in the admin UI, fix image/env/entrypoint, then
`POST /api/admin/mcps/{id}/reconnect`. If every MCP errors at once,
check the host and `socket-proxy` service (`docker compose ps`,
`docker compose logs socket-proxy`) before restarting individual
MCPs.

**Restore / escalate.** Restored when the error share falls back
under 5% with volume held. Escalate to the MCP owner when the MCP is
external to the gateway deployment, and treat a fleet-wide shape as
a gateway-host incident first.

## Runbook: GatewayMcpErrorRateHigh

**Symptom.** One MCP (named by the `workspace`/`mcp` labels) is
above 25% `error`/`unavailable` of its executed calls over 5m, with
at least 20 executed calls in the window, while the fleet-wide share
in [GatewayToolErrorRateHigh](#runbook-gatewaytoolerrorratehigh) may
still be healthy.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_(tool_call_total|mcp_status|mcp_connection_events_total)\{[^}]*mcp="<mcp-slug>"'
docker compose logs app --tail 200 | grep -E 'tool_call_error|tool_call_completed'
```

Read the MCP's container logs in the admin UI
(`GET /api/admin/mcps/{id}/container-logs`).

**Likely causes.** The MCP server is up but failing calls (bad
input class it rejects, downstream dependency of its own, resource
limits); it is flapping between connected and disconnected so calls
hit `unavailable` windows; a recent catalog/image change broke one
tool.

**Action.** Fix the named MCP (logs first), then force a reconnect
(`POST /api/admin/mcps/{id}/reconnect`). If one tool accounts for
the errors and the rest are healthy, consider whether the fault is
the tool's own backend before restarting the whole MCP.

**Restore / escalate.** Restored when the per-MCP error share falls
under 25% with volume held. Escalate to that MCP's owner with the
grouped-by-tool breakdown attached.

## Runbook: GatewayMcpStatusError

**Symptom.** `gateway_mcp_status < 0` for one `{workspace, mcp}` for
over 5m: the manager's last connect-lifecycle outcome for that MCP
is the error state (-1), as opposed to `0` (deliberately stopped,
which never alerts) or `1` (connected).

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_(mcp_status|mcp_connection_events_total|mcp_phase_duration)'
docker compose logs app --tail 100
```

Read the MCP's container logs and its connection diagnostic in the
admin UI; the phase histograms (`preflight`, `image_pull`, `run`,
`initialize`, `list_tools`) show which connect phase fails.

**Likely causes.** Image pull/start failure (missing or wrong image,
registry unreachable); container exits immediately (entrypoint,
missing env/secret); `initialize` timeout against a slow downstream;
repeated crash-loop with the manager's capped exponential backoff
(60s) still retrying.

**Action.** Fix the failing phase (pull the image, correct the
catalog entry, read the container logs), then reconnect
(`POST /api/admin/mcps/{id}/reconnect`). Check free disk before
retrying image pulls in a loop.

**Restore / escalate.** Restored when `gateway_mcp_status` for the
MCP returns to 1. Escalate to the MCP/image owner when the failure
is in the downstream server itself.

## Runbook: GatewayAuditSpoolOldestAgeWarning

**Symptom.** The oldest pending spool event on this replica is over
120s old for over 2m. The relay ticks every 30s, so this is four
missed drain ticks: replay is not keeping up with a recovered (or
never-recovered) ClickHouse writer. Successful audit responses carry
the same state as `spool_pending`; spooled rows are invisible in the
audit viewer until replayed (no merged read).

**Check.** Use the [shared checks](#shared-checks), then:

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_(spool|write|breaker|schema_drift)'
curl -sS "$GATEWAY_URL/readyz"; echo
curl -fsS "$CLICKHOUSE_URL/ping"; echo
docker compose logs clickhouse --tail 50
```

**Likely causes.** ClickHouse unreachable or down (writer degraded,
breaker open fast-failing rows to the spool); ClickHouse reachable
but rejecting inserts (schema drift — see
[GatewayAuditSchemaDrift](#runbook-gatewayauditschemadrift) — disk
full, wrong writer/bootstrap credentials); replay draining slower
than intake after recovery.

**Action.** Fix ClickHouse reachability/credentials/disk first; the
spool replays within one 30s relay tick of the writer recovering —
do not restart the gateway at a ClickHouse outage, its spool is
durable across restarts and restarting cannot fix ClickHouse. Check
the `audit` leg of `/readyz` and the breaker counter in the grep
output to confirm the writer state.

**Restore / escalate.** Restored when `gateway_audit_spool_oldest_age_seconds`
falls back under 120 (0 when the spool empties). Escalate to the
ClickHouse owner when `/ping` fails from the gateway host, or when
the writer stays degraded with ClickHouse itself healthy (then read
the drift and replay-failure runbooks).

## Runbook: GatewayAuditSpoolOldestAgeCritical

**Symptom.** The oldest pending spool event on this replica is over
600s old for over 5m: audit rows have been invisible in the viewer
for at least ten minutes of the oldest row's life, twenty missed
relay ticks. Same cause classes as
[GatewayAuditSpoolOldestAgeWarning](#runbook-gatewayauditspoololdestagewarning);
this alert means the warning was not (or could not be) actioned.

**Check.** The warning check list, plus confirm how much is waiting:

```bash
docker compose exec app ls -lh /var/lib/mcp-gateway/spool
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_'
docker compose logs app --tail 200 | grep -E 'clickhouse_audit|audit_spool'
```

**Likely causes.** Prolonged ClickHouse outage or partition;
schema-drift latch spooling every write (drain is skipped while
drift blocks); bootstrap identity unable to (re)create database or
table after a volume wipe; ClickHouse disk full.

**Action.** Work the warning runbook's causes in order: ClickHouse
process and disk, credentials per role, drift gauge. While the
oldest age approaches the point where the spool bytes approach
`audit_spool_max_mb`, the cap will start dropping the oldest rows —
see [GatewayAuditSpoolRowsDropped](#runbook-gatewayauditspoolrowsdropped)
— so restoring the writer outranks every other action.

**Restore / escalate.** Restored when the oldest-age gauge drops
back under 600 and then drains to 0. Escalate as a data-visibility
incident when the outage crosses your audit-retention tolerance;
the rows are still on disk in the spool until dropped or replayed.

## Runbook: GatewayAuditSpoolPendingWarning

**Symptom.** Over 1000 audit events pending replay on this replica
for over 5m. This is the volume companion to the age rules: a busy
gateway accumulates backlog faster during a writer outage, so the
count alone is traffic-dependent and secondary.

**Check.** The [shared checks](#shared-checks), then compare the
three spool gauges (`gateway_audit_spool_size`,
`gateway_audit_spool_bytes`, `gateway_audit_spool_oldest_age_seconds`)
to tell a fast-growing short outage from a stuck drain.

**Likely causes.** Same ClickHouse-writer causes as the age warning,
scaled by audit traffic volume.

**Action.** Same as
[GatewayAuditSpoolOldestAgeWarning](#runbook-gatewayauditspoololdestagewarning):
restore the writer; the backlog replays on the 30s tick.

**Restore / escalate.** Restored when the pending count falls under
1000. Escalate with the critical variant if the count keeps rising
past 10000.

## Runbook: GatewayAuditSpoolPendingCritical

**Symptom.** Over 10000 audit events pending replay on this replica
for over 5m. At this volume the byte cap is the next event: oldest
rows begin dropping (permanent loss) once the spool passes
`audit_spool_max_mb`.

**Check.** The warning checks, plus spool file sizes:

```bash
docker compose exec app ls -lh /var/lib/mcp-gateway/spool
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_spool'
```

**Likely causes.** Same writer-outage causes as the age rules,
prolonged. Size without age growth means high intake into a stuck
drain; size with age growth means the same stuck drain over more
time.

**Action.** Restore the ClickHouse writer now (see
[GatewayAuditSpoolOldestAgeWarning](#runbook-gatewayauditspoololdestagewarning)).
Raising `audit_spool_max_mb` buys time at the cost of disk; it
never substitutes for fixing the writer, and at cap `0` (unbounded)
the disk itself becomes the cap.

**Restore / escalate.** Restored when the pending count drains
under 10000 and continues to 0. Escalate as an incident if drops
begin (the next runbook) or the writer cannot be restored promptly.

## Runbook: GatewayAuditSpoolBytesHigh

**Symptom.** Pending spool bytes on this replica exceed 50 MiB for
over 5m — half the default 100 MiB per-replica `audit_spool_max_mb`
cap. If you changed the cap, rescale the threshold proportionally;
at cap `0` (unbounded) this rule is a volume early-warning only.

**Check.** The [shared checks](#shared-checks), then the spool
directory listing (sizes only, never bodies) and the byte gauge.

**Likely causes.** A writer outage long enough to accumulate half
the cap; smaller cap than the threshold assumes; oversized audit
rows (`audit_arguments_mode=full` stores complete tool arguments).

**Action.** Restore the ClickHouse writer. Treat any growth toward
the cap as time-boxed: at the cap the oldest rows drop (see
[GatewayAuditSpoolRowsDropped](#runbook-gatewayauditspoolrowsdropped)),
starting with `.dead` quarantine rows, then real pending rows.

**Restore / escalate.** Restored when pending bytes fall under the
threshold. Escalate with the pending/age rules when bytes keep
rising despite a healthy-looking writer.

## Runbook: GatewayAuditSpoolWriteFailures

**Symptom.** `gateway_audit_spool_write_failures_total` increased in
the last 5m. Unlike a healthy spool buffer, a failed append loses
its row outright: it is never reported as spooled and never reaches
ClickHouse or the viewer.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_spool_write_failures_total'
docker compose exec app ls -lh /var/lib/mcp-gateway/spool
docker compose logs app --tail 200 | grep -E 'audit_spool_write_failed|clickhouse_audit_spool_failed'
df -h /var/lib/mcp-gateway/spool 2>/dev/null; docker compose exec app df -h /var/lib/mcp-gateway/spool
```

**Likely causes.** Spool directory unwritable (volume permissions,
read-only mount after a compose change, owner-only `0600`/`0700`
enforcement) or the spool volume full — distinct from a ClickHouse
outage, which spools successfully.

**Action.** Fix the spool path: restore the `audit_spool` volume
mount and write permission for the app user (`gateway`, uid
`10001`), free disk. Rows already lost stay lost; note the window
from the log timestamps for the audit record.

**Restore / escalate.** Restored when the counter stops increasing
while spool traffic continues. Escalate to the host/volume owner
when the directory cannot be made writable.

## Runbook: GatewayAuditSpoolReplayFailures

**Symptom.** More than 50 spool replay insert attempts failed in
5m on this replica. Retries run once per 30s tick and an individual
poison row quarantines to `.dead` after 5 attempts, so failure
volume at this level is a writer/ClickHouse/schema problem, not one
bad row.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_(spool_replay|spool_quarantined|spool_bad_lines|schema_drift|breaker)'
curl -fsS "$CLICKHOUSE_URL/ping"; echo
docker compose logs app --tail 200 | grep -E 'clickhouse_audit|audit_spool'
docker compose logs clickhouse --tail 50
```

**Likely causes.** ClickHouse accepting connections but rejecting
inserts (disk full, read-only store, table dropped/recreated under
the writer); schema drift latching the drain; writer credentials
revoked or rotated on the ClickHouse side only; a poison-row stream
large enough to keep every tick failing before quarantine catches up
(check the quarantined counter and `audit_spool_row_quarantined`
log lines).

**Action.** Fix the rejecting cause on the ClickHouse side (space,
grants, drift per
[GatewayAuditSchemaDrift](#runbook-gatewayauditschemadrift)). Do
not delete spool files to "clear" failures: pending rows replay once
the writer accepts inserts, and deletion is unrecoverable loss.

**Restore / escalate.** Restored when the replay-failure rate falls
and `gateway_audit_spool_replay_success_total` starts increasing.
Escalate to the ClickHouse owner with the log lines and the drift
gauge value.

## Runbook: GatewayAuditSpoolRowsDropped

**Symptom.** `gateway_audit_spool_dropped_total` (active spool) or
`gateway_audit_spool_dead_dropped_total` (`.dead` quarantine) rose
in the last 5m: cap enforcement dropped the oldest rows. Active-row
drops are permanent audit-history loss; `.dead` drops are poison
rows that already failed replay five times — sacrificed first by
design, but still worth reading as a replay-health signal.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_spool_(dropped|dead_dropped|bytes|size|oldest_age)'
docker compose logs app --tail 500 | grep -E 'audit_spool_cap_dropped_oldest|audit_spool_dead_cap_dropped_oldest'
docker compose exec app ls -lh /var/lib/mcp-gateway/spool
```

The log lines carry `dropped` counts (and `cap_bytes` for the active
spool) — record them; they bound the loss window.

**Likely causes.** ClickHouse writer outage long enough for the
spool to exceed `audit_spool_max_mb` (default 100 MiB per replica;
combined budget across active, draining, and `.dead` segments);
cap lowered below the already-spooled volume.

**Action.** Restore the ClickHouse writer first — every minute at
the cap drops more history. Raising `audit_spool_max_mb` is a
legitimate bridge if disk allows, applied in Settings; it stops
further drops but cannot recover rows already dropped. There is no
replay for dropped rows: they exist only in those log lines.

**Restore / escalate.** Restored when drops stop and the remaining
spool drains, but the dropped rows are **not** restored by recovery.
Escalate as an audit-loss incident: attach the dropped counts and
time window, and check whether downstream consumers of the audit
feed need notification.

## Runbook: GatewayAuditSchemaDrift

**Symptom.** `gateway_audit_schema_drift_issues > 0` for over 5m:
at the last schema ensure, an `audit_logs` column type differed
from what the writer expects. Type mismatches are never
auto-modified (narrowing could destroy data): the writer keeps
serving reads but spools writes, and skips spool drain, until the
type is fixed **and the gateway is restarted** — drift is rechecked
only when the schema is ensured at startup/relay recovery, so the
gauge stays latched in the meantime.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_audit_schema_drift_issues'
docker compose logs app --tail 200 | grep -E 'clickhouse_audit_schema_drift'
curl -sS -G "$CLICKHOUSE_URL/" --data-urlencode "database=$CLICKHOUSE_DB" --data-urlencode "query=SHOW CREATE TABLE audit_logs"
```

The drift log line names the mismatched column(s). Compare against
the writer's expectation in
[Database](database.md#least-privilege-clickhouse-roles) and the
schema-ensure code path before changing anything.

**Likely causes.** Manual `ALTER` on `audit_logs` (or a ClickHouse
upgrade changing a type's canonical form); restoring a backup with
different column types into the audit database; gateway upgrade
expecting newer column types than the table has.

**Action.** Fix the column type in ClickHouse
(`ALTER TABLE audit_logs MODIFY COLUMN ...` as the bootstrap
identity), then restart the gateway so the next schema ensure
rechecks drift and clears the latch. Missing columns, by contrast,
are added automatically at ensure and do not need this runbook.

**Restore / escalate.** Restored when the gauge returns to 0 after
the restart and the spool drains. Escalate to the ClickHouse owner
when the correct type is ambiguous — widening vs narrowing changes
what history survives.

## Runbook: GatewayNotifierUnhealthy

**Symptom.** `gateway_notifier_healthy == 0` on one channel for over
2m on this replica. Impact is degraded convergence, not incorrect
state: config/catalog/skill snapshots converge by revision polling,
HITL waiters fall back to a 1s poll, and grant-cache entries expire
on their 30s TTL — so changes and approval decisions still land,
just slower, and reconnect churn may add load. Channel meaning:
`mcp_gateway_approvals` → HITL wakeups; `mcp_gateway_config`,
`mcp_gateway_catalog`, `mcp_gateway_skill_catalog` → snapshot
convergence; `mcp_gateway_policy_grants` → RBAC grant invalidation.

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_notifier_'
curl -sS "$GATEWAY_URL/readyz"; echo
docker compose logs app --tail 100 | grep -iE 'notifier|listen'
docker compose logs db --tail 50
```

The reconnect counter (`gateway_notifier_reconnects_total`) rising
while healthy stays 0 means the connection keeps dropping;
healthy 0 with no reconnects means the listener loop is stuck or
never connected.

**Likely causes.** Postgres down or restarted (LISTEN connections
drop with it); network/permission change between the app and
Postgres; Postgres `max_connections` pressure against the dedicated
NullPool listener engines; a wedged listener health-ping loop on
this replica only.

**Action.** Fix Postgres reachability first — the gateway cannot
LISTEN to a database it cannot connect to. If Postgres is healthy
and only this replica's channel is down, restart the `app` service
on that replica (listener state is process-local; polling has kept
state convergent meanwhile).

**Restore / escalate.** Restored when `gateway_notifier_healthy`
returns to 1 for the channel. Escalate to the database owner when
LISTEN connections cannot be established from any replica, and to
the HITL path owner when only `mcp_gateway_approvals` is affected
fleet-wide.

## Runbook: GatewayHitlApprovalTimeouts

**Symptom.** At least 10 HITL approvals expired/timed out undecided
in 10m, sustained for 10m. Each is a tool call denied with
`hitl_timeout` after waiting `hitl_timeout_seconds` (default 300s).
A single timeout is a slow human; volume at this rate means
approvers cannot see or cannot answer the queue. Note there is no
pending-approvals series: this rule counts completed timeouts only,
so a queue silently filling without anyone waiting on it yet is
invisible here (see [Known signal gaps](#known-signal-gaps)).

**Check.**

```bash
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_hitl_approval_total'
curl -fsS "$GATEWAY_URL/metrics" | grep -E '^gateway_notifier_healthy'
docker compose logs app --tail 500 | grep -E 'hitl_approval_created|hitl_timeout|hitl_expired|hitl_rejected'
```

`hitl_approval_created` log lines carry `approval_id`, `mcp_id`,
`tool`, and `expires_at` extras; a created approval with no matching
decision line is still pending. Compare the `status` breakdown:
rising `timeout`/`expired` with healthy `approved` volume points at
approver availability; everything stalled points at the wakeup/DB
path.

**Likely causes.** Approvers absent or the approval UI/notification
path down (benign for the gateway, real for callers); the approvals
LISTEN channel unhealthy (see
[GatewayNotifierUnhealthy](#runbook-gatewaynotifierunhealthy) —
the 1s poll bounds, but does not eliminate, added latency);
database polling errors under load; approval emails/links (where
configured) not reaching approvers.

**Action.** Confirm approvers can open a pending approval and decide
it; fix the NOTIFY path or database issue the checks name. Do not
raise `hitl_timeout_seconds` to silence this alert without telling
callers their calls will block longer per pending approval.

**Restore / escalate.** Restored when undecided expiries stop
accumulating and approved decisions flow again. Escalate to the
approver-operations owner when the gateway side is healthy and the
queue is simply unanswered.

## Known signal gaps

Symptoms with no (or no reliable) Prometheus signal at HEAD, and the
manual check that covers each until instrumentation exists. Nothing
here is papered over with an invented series.

- **Pending HITL approvals have no gauge or age series.**
  `gateway_hitl_approval_total` counts completed decisions only
  (`approved`, `rejected`, `expired`, `timeout`, `failed`,
  `unavailable`, `not_found`), so a growing undecided queue is
  invisible until decisions or timeouts happen. Manual check: the
  `hitl_approval_created` log lines without a matching decision
  line, and the status breakdown in
  [GatewayHitlApprovalTimeouts](#runbook-gatewayhitlapprovaltimeouts).
- **Readiness without a prober.** No native readiness series exists;
  without an operator prober on `/readyz`, database/manager outages
  surface only via scrape-down (if the process dies) or not at all.
  If your load balancer already probes `/readyz`, its 503s also
  appear in `gateway_http_requests_total{endpoint="/readyz"}` as a
  corroborating manual check — traffic-dependent, so not ruled on.
- **Deliberately stopped MCPs do not alert.** `gateway_mcp_status`
  `0` is a deliberate stop and `gateway_mcp_status` is absent for an
  MCP that never completed a connect attempt; neither fires
  [GatewayMcpStatusError](#runbook-gatewaymcpstatuserror). Manual
  check: MCP state in the admin UI / `GET /api/health` (admin).
- **Per-tool error paging.** Deliberately no rule (cardinality);
  localize by grouping `gateway_tool_call_total` by `tool` in the
  error-rate runbooks.
- **No latency rule.** Histograms exist
  (`gateway_tool_call_duration_seconds`,
  `gateway_http_request_duration_seconds`,
  `gateway_hitl_approval_duration_seconds`) but latency budgets are
  deployment-specific; the starting set alerts on symptoms with
  code-fixed scales only. Add your own duration rules if you have a
  budget to defend.
- **Spool sub-counters without dedicated rules.**
  `gateway_audit_breaker_spooled_total` rises on every writer outage
  by design (30s breaker fast-fail) and is covered by the spool age
  rules; `gateway_audit_spool_quarantined_total` and
  `gateway_audit_spool_bad_lines_total` are corroborating counters
  in the replay runbook, not paging signals on their own.
- **Admin API 5xx burn.** `gateway_http_requests_total` by
  `endpoint`/`status` supports it, but the starting set covers the
  agent-facing symptom (tool RED) and readiness instead; check the
  counter by endpoint when triaging scrape/readiness alerts.

## See also

- [Observability](observability.md) — metric catalogue and log format
- [Database](database.md) — ClickHouse roles, audit readiness leg, spool visibility
- [Troubleshooting](troubleshooting.md) — symptom table for the same failure classes