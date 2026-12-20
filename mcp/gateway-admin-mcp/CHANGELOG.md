# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-20

### Added

- Standalone stdio admin MCP (`mcp-gateway-admin-mcp`, import
  `gateway_admin_mcp`) over the mcp-gateway public REST API `/api/v1` via
  `mcp-gateway-client` (path source until the client is published).
- Curated 56-tool allowlist over the 57 public operations (cache flush
  excluded) with annotations, destructive-tool `confirm=true`, and a
  `ReadOnlyGuard` at registration and the client seam.
- Read-only by default (`MCP_GATEWAY_READ_ONLY=true`); writes additionally
  require `MCP_GATEWAY_TOKEN_WRITE_SCOPE=true` because no public endpoint
  reports token scopes.
- Coded RFC 9457 error mapping, secret redaction, correlation ids, golden
  tool/error snapshots, fake-client tests and an opt-in seeded integration
  suite.
- Digest-pinned non-root Dockerfile and a tag-gated, operator-gated GHCR
  workflow (nothing is published; no catalog entry).
