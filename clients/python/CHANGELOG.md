# Changelog

All notable changes to `mcp-gateway-client` are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0]

### Added

- Initial release of `mcp-gateway-client` (import `mcp_gateway_client`),
  generated from the mcp-gateway public API contract `/api/v1`.
- Generated pydantic wire models for the public contract, with a reproducible
  generator and a freshness check.
- Hand-written operation registry covering all 57 public operations, with
  duplicate/missing/unregistered detection, method/scope consistency and a
  `--check` CLI.
- Bearer-only transport (`SecretStr` token, no cookies or CSRF), TLS always on,
  redirects always off, finite bounded timeouts and credential-redacting
  request/response reprs.
- Typed RFC 9457 error hierarchy preserving `code`, `detail`, `errors`,
  `blockers` and `request_id`, with canonical status mapping.
- Safe-method-only retries with full-jitter backoff and attempt/elapsed
  budgets; list-envelope pagination helpers.
- Typed resources for identity, workspaces (user and admin), groups, MCPs,
  agents, policies, cache, skills and audit reads.
- Synchronous `McpGatewayClient` and asynchronous `AsyncMcpGatewayClient`
  facades with an `execute()` escape hatch.
- Fake sync/async transports and problem-response builders in
  `mcp_gateway_client.testing`.
- Tag-gated PyPI Trusted Publishing workflow (operator-gated; nothing is
  published by this change).
