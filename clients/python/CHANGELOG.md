# Changelog

All notable changes to `mcp-gateway-client` are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- The client now depends on the exact-pinned shared runtime
  `quoin-client==0.1.0` from PyPI (not path/workspace/dev-only). Generic
  transport/security defaults (httpx redirects off, TLS on, `trust_env` off,
  bounded response reads), retry constants, redaction primitives and testing
  doubles are delegated to quoin-client while keeping the host-owned
  models, operations, resources, facade, error taxonomy/messages,
  codegen/contract/wheel scripts, CLI/checks and public API. Transport maps
  quoin `ResponseTooLargeError`/`ConfigurationError` into the client's
  non-retryable/protocol and configuration error taxonomy, and the executor
  preserves already-typed transport `McpGatewayClientError`s (no retry/wrap).

- Client dev tooling (`scripts/generate_models.py`,
  `scripts/check_openapi_contract.py` and `scripts/check_wheel.py`) now uses
  the exact-pinned `quoin-devtools==0.1.0` package from PyPI for generic
  codegen/freshness, contract-check building blocks and wheel/sdist
  inspection. The client keeps its repository paths, generator options/model
  policy, operation registry, contract checks/naming and distribution policy;
  generated models and the public contract are unchanged. The model generator
  now uses the shared CLI's generic help description and stale hint
  (`regenerate with the repository's generate_models script`) while keeping
  the `--output` default, `--check` behavior and exit codes.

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
