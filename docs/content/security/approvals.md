---
title: "HITL approvals"
section: "Security"
order: 14
---

# HITL approvals

Human-in-the-loop (HITL) approvals let you require a manual decision before a
tool call executes. When enabled, the gateway pauses the call, sends a webhook
to an external approval system, and waits for an approve/reject response.

## How it works

1. **Policy configuration** — A policy has `hitl_webhook_url` and permissions
   with `requires_hitl: true` for specific `(mcp_id, tool_name)` pairs.
   In the policy editor, grant access either to explicit tools or via an
   explicit **All tools (*)** selection — an empty tool list is no longer an
   implicit wildcard. A default approval switch applies to the whole grant,
   with per-tool overrides shown beneath it so mixed HITL settings survive an
   edit without being silently escalated. Selecting **All tools** with approval
   enabled applies to every tool — per-tool exemptions are not supported because
   the effective HITL check is a union of the wildcard and per-tool rows.
2. **Agent calls tool** — Gatekeeper asks `HitlApprovalService` for a matching
   HITL policy; the service creates a `ToolApproval` row (status `pending`)
   and sends a webhook.
3. **External system decides** — The webhook payload contains approve/reject
   URLs with one-time HMAC tokens.
4. **Gateway resumes** — On approve, the tool executes. On reject, the agent
   gets an error. Timeout (`hitl_timeout_seconds`, default 300s) →
   approval expires, call fails.

## No webhook configured: confirm fallback (D5)

`requires_hitl` rows are accepted without a `hitl_webhook_url`. When no
covering policy webhook is configured, the call proceeds only if the
top-level argument `confirm` is exactly `true`; the gateway strips
`confirm` before forwarding (upstream tools never see it) and records
`hitl_confirm_fallback: true` and `tool_class` in the tool-call audit
details. Without an exact `confirm: true` the call is denied with
reason `hitl_confirm_required`. Confirm-fallback calls bypass the
response cache entirely. When a webhook IS configured the approval
flow above applies unchanged and `confirm` is not stripped.

## Scaling and latency

Waiting calls never hold a database session. Decisions are broadcast with
Postgres `NOTIFY` on the `mcp_gateway_approvals` channel, and every replica
keeps one `LISTEN` connection, so an approval served by replica B wakes the
call blocked on replica A immediately. A one-second fallback poll covers a
dropped notification; no configuration is required.

## Webhook payload

```json
{
  "approval_id": 42,
  "agent_name": "my-agent",
  "tool_name": "create_issue",
  "mcp_name": "GitHub",
  "policy_name": "github-write-policy",
  "arguments": { "title": "Bug", "body": "..." },
  "ip_address": "10.0.0.5",
  "approve_url": "http://gateway/api/approvals/42/approve?token=...",
  "reject_url": "http://gateway/api/approvals/42/reject?token=...",
  "expires_at": "2026-11-14T12:00:00Z"
}
```

`tool_name` is the native name used in the policy permission (not the
namespaced name an agent sees in `tools/list`).

## Approval endpoints

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/approvals/{id}/approve` | Approve (requires `approved_by` body + `token` query) |
| `POST` | `/api/approvals/{id}/reject` | Reject (requires `rejected_by`, `rejection_reason` + `token` query) |

No session or API key — the HMAC token authenticates the request.

## Token security

Tokens are HMAC-SHA256 signed with `approval_secret`, an encrypted, write-only
secret in `app_secrets`. A random value is generated on first boot when none is
configured. Properties:

- **Action-bound** — approve token cannot be used on reject endpoint
- **Expiring** — tied to approval `expires_at`
- **Single-use** — enforced by `pending`→`approved/rejected` transition
- **Constant-time compare** — prevents timing attacks

## Webhook signing (optional)

Set `webhook_secret` to sign outbound payloads:

```
X-Gateway-Signature: sha256=<hex>
```

Verify in your webhook handler to ensure the request came from the gateway.

## SSRF protection

Outbound webhook URLs are validated twice:

1. **At save time** — syntactic check (`check_webhook_url`)
2. **At dispatch** — full DNS resolution + reserved-range screening
   (`resolve_webhook_host`), with redirect following (307/308 only, max 3 hops,
   each hop re-screened)

Private IPs, localhost, link-local, and cloud metadata endpoints are blocked.

## Configuration

| Setting | Default | Purpose |
|----------|---------|---------|
| `hitl_timeout_seconds` | `300` | How long a call waits for a decision (5 min) |
| `webhook_secret` | `""` | HMAC key for outbound webhooks |
| `approval_secret` | *generated* | HMAC key for approve/reject tokens |

## Policy setup (API)

```bash
# Create policy with HITL webhook
curl -X POST http://localhost:8001/api/admin/policies \
  -H "Cookie: mcp_admin_session=..." \
  -H "Content-Type: application/json" \
  -d '{
    "workspace_id": 1,
    "name": "github-write",
    "hitl_webhook_url": "https://approvals.example.com/webhook",
    "permissions": [
      {"mcp_id": 2, "tool_name": "create_issue", "requires_hitl": true}
    ],
    "agent_ids": [5]
  }'
```

## Audit

The request and every HITL decision are audited in ClickHouse:

| Operation | Details |
|-----------|---------|
| `tool_approval_requested` | `approval_id`, `agent_id`, `mcp_id`, `tool_name`, `policy_id`, `args_hash` |
| `tool_approval_approved` | `approved_by` |
| `tool_approval_rejected` | `rejected_by`, `rejection_reason` |
| `tool_call` (confirm fallback) | `hitl_confirm_fallback: true`, `tool_class` |

The request row is written as soon as the pending approval exists, so a call
that is never decided still appears in the audit log. All three operations
belong to the `approval_decision` dataset (`action=request|approve|reject`).

## See also

- [Security overview](index.md)
- [Operations → Configuration](../operations/configuration.md#hitl-human-in-the-loop)
- [Agent authentication](../agent-auth.md)