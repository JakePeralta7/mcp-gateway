"""Agent-edge ``tools/list`` wire-shape helpers (T27a).

Owns the pieces of the list contract that are shared by the gateway server
(pagination, version gating) and the gatekeeper/search seams (sorting,
cache hints):

* Deterministic ordering -- tools are sorted by their (already unique)
  namespaced name, so handle iteration order can never leak onto the wire.
* Cursor pagination -- opaque, HMAC-signed, name-based cursors. The cursor
  names the last tool of the previous page and carries a fingerprint of the
  whole sorted catalog; a catalog change between pages therefore fails
  closed with an invalid-cursor error instead of silently duplicating or
  skipping tools. There is no pre-existing cursor pattern in this codebase
  (``rg cursor src/`` was empty) and the SDK does not paginate for handler
  authors, so this is the implementer-designed token the brief allows.
* ``ttlMs``/``cacheScope`` -- in the installed SDK (``mcp`` 2.3.0) and in
  the 2026-07-28 spec these are *result-level* fields of
  ``ListToolsResult`` (``CacheableResult``), not fields of ``Tool``: the
  SDK ``Tool`` model has no such fields and silently drops them on parse.
  The gateway therefore (a) aggregates the downstream list-result hints
  onto its own ``ListToolsResult`` and (b) stamps each namespaced tool's
  ``_meta`` with its source handle's hints under ``gatewayCacheHints`` so
  the hints also survive search rendering, where there is no result
  envelope. Both are gated to modern (2026-07-28+) negotiated versions.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from typing import Literal

import mcp.types as types
from mcp.types.version import LATEST_MODERN_VERSION, is_version_at_least

# Bounded server-chosen page size (spec: "Page size is determined by the
# server"). 100 keeps a single-MCP catalog (the common case) on one page
# while bounding the worst-case payload of a multi-MCP agent; each tool
# definition is typically ~1 KB, so a page stays well under 1 MB.
TOOLS_LIST_PAGE_SIZE = 100

_CURSOR_DOMAIN = b"mcp-gateway/tools-list-cursor/v1"
_CURSOR_MAX_LEN = 1024
_CURSOR_VERSION = 1

# ``_meta`` key carrying one tool's source-handle cache hints. ``_meta`` is
# the spec's extensibility point and round-trips through every conversion
# seam here (namespacing copy, FastMCP search rendering).
CACHE_HINTS_META_KEY = "gatewayCacheHints"

CacheScope = Literal["public", "private"]


def supports_cache_hints(protocol_version: str | None) -> bool:
    """Whether ``ttlMs``/``cacheScope`` exist in the negotiated revision.

    Uses the installed SDK's version constants (``LATEST_MODERN_VERSION``
    is ``"2026-07-28"``, the first revision with cacheable results).
    Unknown or missing versions are conservative: ``is_version_at_least``
    returns False for strings it does not know, so the newest fields are
    stripped for them.
    """
    return is_version_at_least(protocol_version or "", LATEST_MODERN_VERSION)


def sort_tools(tools: Sequence[types.Tool]) -> list[types.Tool]:
    """Stable sort by tool name (namespaced names are unique per agent)."""
    return sorted(tools, key=lambda tool: tool.name)


def catalog_fingerprint(names: Sequence[str]) -> str:
    """Fingerprint of a sorted name list; binds a cursor to one catalog."""
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()


# Per-process random fallback key, generated exactly once on first use
# and shared by every codec in this process (see CursorCodec._resolve_key).
_FALLBACK_KEY: bytes | None = None
_FALLBACK_KEY_LOCK = threading.Lock()


def _process_fallback_key() -> bytes:
    global _FALLBACK_KEY
    if _FALLBACK_KEY is None:
        with _FALLBACK_KEY_LOCK:
            if _FALLBACK_KEY is None:
                _FALLBACK_KEY = secrets.token_bytes(32)
    return _FALLBACK_KEY


def derive_cursor_key(secret: str | None) -> bytes:
    """Derive a cursor signing key from a server secret.

    With a secret configured (the persisted ``approval_secret``, generated
    once by ConfigStore and shared by every replica) the key is derived
    under a domain separator, so cursors survive restarts and work across
    replicas. Without one, returns the process-wide random fallback key
    (generated once, then stable): cursors then fail closed after a
    restart and the client re-fetches from page one, which the spec
    sanctions for invalid cursors. Callers that read the secret from
    mutable settings should resolve lazily per operation (CursorCodec
    secret_provider), never snapshot at construction.
    """
    if secret:
        return hmac.new(secret.encode("utf-8"), _CURSOR_DOMAIN, hashlib.sha256).digest()
    return _process_fallback_key()


class InvalidCursorError(ValueError):
    """A client-supplied cursor is forged, malformed, or stale."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class CursorCodec:
    """Opaque integrity-protected pagination cursors.

    Wire format: ``b64url(payload_json) + "." + b64url(hmac_sha256)`` where
    the payload is ``{"v": 1, "after": <last tool name>, "fp": <catalog
    fingerprint>}``. Threat reasoning: the cursor is only ever interpreted
    against the *caller's own* RBAC-filtered, sorted catalog recomputed on
    that request, so even a forged position cannot reach another agent's
    tools -- but unsigned offsets would still let a client silently skip
    or repeat its own tools and mask catalog changes. Signing plus the
    catalog fingerprint make any tampering (or a catalog change between
    pages) a coded invalid-cursor error instead.

    Key resolution is per operation, mirroring
    ``security/approval_tokens`` reading ``settings.approval_secret`` at
    call time: an explicit ``key`` wins; otherwise ``secret_provider()``
    is consulted on every encode/decode and, when it returns a secret,
    the signing key is derived from it at that moment (so construction
    ordering vs config preload cannot strand the gateway on a random
    key, and secret rotation fails old cursors closed). Only when no
    secret is present does resolution fall back to the process-wide
    random key, generated exactly once and reused for the process
    lifetime -- never regenerated per call or per codec instance.
    """

    def __init__(
        self,
        key: bytes | None = None,
        *,
        secret_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self._key = key
        self._secret_provider = secret_provider
        self._derived_cache: tuple[str, bytes] | None = None

    def _resolve_key(self) -> bytes:
        if self._key is not None:
            return self._key
        if self._secret_provider is not None:
            secret = self._secret_provider()
            if secret:
                if self._derived_cache is None or self._derived_cache[0] != secret:
                    self._derived_cache = (secret, derive_cursor_key(secret))
                return self._derived_cache[1]
        return _process_fallback_key()

    def _sign(self, payload_b64: str) -> str:
        mac = hmac.new(self._resolve_key(), payload_b64.encode("ascii"), hashlib.sha256)
        return _b64url_encode(mac.digest())

    def encode(self, *, after: str, fingerprint: str) -> str:
        payload = json.dumps(
            {"v": _CURSOR_VERSION, "after": after, "fp": fingerprint},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        payload_b64 = _b64url_encode(payload)
        return f"{payload_b64}.{self._sign(payload_b64)}"

    def decode(self, cursor: str, *, fingerprint: str) -> str:
        """Return the ``after`` tool name, or raise ``InvalidCursorError``."""
        if not cursor or len(cursor) > _CURSOR_MAX_LEN or not cursor.isascii():
            raise InvalidCursorError("malformed cursor")
        parts = cursor.split(".")
        if len(parts) != 2:
            raise InvalidCursorError("malformed cursor")
        payload_b64, signature = parts
        expected = self._sign(payload_b64)
        if not hmac.compare_digest(expected.encode("ascii"), signature.encode("ascii")):
            raise InvalidCursorError("cursor signature mismatch")
        try:
            payload = json.loads(_b64url_decode(payload_b64))
        except Exception as exc:  # noqa: BLE001 - any decode failure is a bad cursor
            raise InvalidCursorError("malformed cursor payload") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("v") != _CURSOR_VERSION
            or not isinstance(payload.get("after"), str)
            or not payload["after"]
            or payload.get("fp") != fingerprint
        ):
            raise InvalidCursorError("cursor does not match this catalog")
        return payload["after"]


def paginate_tools(
    tools: Sequence[types.Tool],
    cursor: str | None,
    *,
    codec: CursorCodec,
    page_size: int = TOOLS_LIST_PAGE_SIZE,
) -> tuple[list[types.Tool], str | None]:
    """Slice one page out of a sorted catalog.

    ``tools`` must already be sorted by name (see :func:`sort_tools`).
    Returns ``(page, next_cursor)``; ``next_cursor`` is None on the last
    page. A non-None ``cursor`` that does not decode for this exact
    catalog raises :class:`InvalidCursorError`.
    """
    if page_size < 1:
        raise ValueError(f"page_size must be >= 1, got {page_size}")
    names = [tool.name for tool in tools]
    fingerprint = catalog_fingerprint(names)
    start = 0
    if cursor is not None:
        after = codec.decode(cursor, fingerprint=fingerprint)
        start = bisect_right(names, after)
    page = list(tools[start : start + page_size])
    next_cursor = None
    if start + page_size < len(tools):
        next_cursor = codec.encode(after=page[-1].name, fingerprint=fingerprint)
    return page, next_cursor


def aggregate_cache_hints(candidates: Iterable[int | None]) -> tuple[int, CacheScope]:
    """Aggregate downstream list-result TTLs into the gateway's own hint.

    The aggregate is only as fresh as its stalest source, so the TTL is
    the minimum over contributing handles (a handle with no captured hint
    -- legacy downstream, never connected, or contributing nothing fresh
    -- counts as 0, immediately stale). The scope is always ``"private"``:
    the gateway's list is RBAC-filtered per agent, and the spec's caching
    model reserves ``"public"`` for results identical for every caller --
    a cached filtered catalog must never be served to a different
    authorization context.
    """
    values = [0 if value is None else max(0, value) for value in candidates]
    ttl_ms = min(values) if values else 0
    return ttl_ms, "private"


def with_cache_hints(tool: types.Tool, *, ttl_ms: int, cache_scope: str) -> types.Tool:
    """Copy ``tool`` with its source handle's hints stamped into ``_meta``."""
    meta = dict(tool.meta or {})
    meta[CACHE_HINTS_META_KEY] = {"ttlMs": max(0, ttl_ms), "cacheScope": cache_scope}
    return tool.model_copy(update={"meta": meta})


def without_cache_hints(tool: types.Tool) -> types.Tool:
    """Copy ``tool`` with the gateway cache-hint ``_meta`` entry removed."""
    if not tool.meta or CACHE_HINTS_META_KEY not in tool.meta:
        return tool
    meta = dict(tool.meta)
    del meta[CACHE_HINTS_META_KEY]
    return tool.model_copy(update={"meta": meta or None})


def finalize_tools_page(
    page: Sequence[types.Tool], *, protocol_version: str | None
) -> list[types.Tool]:
    """Version-gate per-tool cache hints for one ``tools/list`` page.

    Modern negotiated versions keep the ``_meta`` hints; legacy and
    unknown versions get the pre-T27a tool shape. (The result-level
    ``ttlMs``/``cacheScope`` fields are additionally sieved by the SDK's
    per-version serializer on the wire for legacy clients.)
    """
    if supports_cache_hints(protocol_version):
        return list(page)
    return [without_cache_hints(tool) for tool in page]
