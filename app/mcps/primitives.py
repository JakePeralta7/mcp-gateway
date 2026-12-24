"""Downstream primitives substrate: capture, namespacing, owner identity (T30a).

Serving resources/prompts to agents lands in T30b/T31; this module is the
shared substrate both ride on:

* **Capture** -- at connect (``mcps/connection.py``) and on downstream
  ``list_changed`` refresh (``mcps/manager.py``) the gateway records each
  downstream's negotiated capabilities and its static resources, resource
  templates, and prompts (definitions only, never contents). Downstream
  pagination is walked to completion under a stated per-list bound;
  failures degrade per primitive (recorded on the handle) and never block
  tool serving.
* **URI namespacing** -- gateway-visible resource URIs are
  ``gw.{ws_slug}.{mcp_slug}+{original_uri}`` (corrected spec, T29
  section 4.2a): the ``.`` separator makes the workspace/MCP boundary
  structural (slugs are ``[a-z0-9-]`` and may contain ``-``, so a ``-``
  separator would be ambiguous), the FIRST ``+`` is the delimiter (an
  original scheme such as ``git+ssh`` survives intact), and the original
  URI -- including template ``{vars}`` -- is preserved byte-for-byte
  after it. Parsing is structural and fail-closed; owner resolution
  (handle existence + workspace match) lives at the gatekeeper seam.
  Subscribe identity for T30b: agent-side keys are the full namespaced
  URI, downstream keys are the stripped original (see
  ``strip_resource_namespace``).
* **Prompt namespacing** -- prompt names ride the tools scheme
  ``{ws}__{mcp}__{prompt}`` (first-two-separators parse), exactly like
  tool names.
* **Template matching** -- ``template_matches`` matches a stripped
  original URI against an owner handle's templates, the phase-1
  visibility/routing rule T30b/T31 build on.

No agent-edge handlers live here: ``resources/*`` and ``prompts/*``
methods stay unregistered (-32601) until the serving tasks.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

import mcp.types as types

logger = logging.getLogger(__name__)

# Per-list downstream capture bound (T30a): a connect/refresh walk aborts
# (degrading that primitive, recorded on the handle) rather than truncating
# silently once a downstream list exceeds this many items. Definitions are
# small (hundreds of bytes), so 10k items is a few MB worst-case per handle
# and far beyond any real catalog; the bound exists so a hostile or broken
# downstream cannot make capture consume unbounded memory/time.
PRIMITIVES_CAPTURE_MAX_ITEMS_PER_LIST = 10_000

# Page/request bound per list walk (fix round 1): the item bound plus the
# repeated-cursor guard do not terminate against a downstream returning
# zero-item pages with a fresh nextCursor each time -- and seen_cursors
# would grow without bound. Equal to the item bound, so any legitimate
# walk carrying at least one item per page completes within both bounds,
# while empty-page loops abort and degrade like an item-bound breach.
# Also caps seen_cursors growth at this many entries.
PRIMITIVES_CAPTURE_MAX_PAGES = 10_000

_SLUG_RE = re.compile(r"[a-z0-9-]+")
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*")
_TEMPLATE_VAR_RE = re.compile(r"\{([^{}]+)\}")
_TEMPLATE_VAR_NAME_RE = re.compile(r"[A-Za-z0-9_]+")

_GW_SCHEME_PREFIX = "gw."

# Machine-readable reasons carried by the coded resolution errors below.
REASON_MALFORMED = "malformed"
REASON_UNKNOWN_HANDLE = "unknown_handle"
REASON_WORKSPACE_MISMATCH = "workspace_mismatch"


class InvalidResourceUriError(ValueError):
    """A namespaced resource URI cannot be resolved to an owner handle.

    Substrate error for the T30b serving layer, which maps it to
    ``MCPError(code=INVALID_PARAMS (-32602), message="invalid resource
    uri")`` -- the same coded shape ``gateway_server._list_tools`` uses
    for an invalid tools cursor. ``reason`` is one of ``malformed``
    (structural parse / slug validation failed), ``unknown_handle`` (no
    handle for the parsed workspace/MCP pair), or ``workspace_mismatch``
    (the handle belongs to another workspace than the caller's).
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class InvalidPromptNameError(ValueError):
    """A namespaced prompt name cannot be resolved to an owner handle.

    Same contract as ``InvalidResourceUriError``, for the T31 serving
    layer to map to a coded -32602 ``MCPError``.
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


# -- URI scheme / namespacing -------------------------------------------------


def is_namespaceable_uri(uri: str) -> bool:
    """Whether ``uri`` has a parseable ``scheme:`` prefix.

    Only schemed URIs can be namespaced (T29 section 4.2a); schemeless
    originals are fail-closed-dropped at finalize instead of being
    advertised verbatim. The scheme candidate is everything before the
    first ``:`` and must match the URI scheme grammar
    ``[A-Za-z][A-Za-z0-9+.-]*``.
    """
    colon = uri.find(":")
    if colon <= 0:
        return False
    return _SCHEME_RE.fullmatch(uri[:colon]) is not None


@dataclass(frozen=True)
class ParsedResourceUri:
    """Structural parse of a gateway-namespaced resource URI."""

    ws_slug: str
    mcp_slug: str
    original_uri: str


def namespace_resource_uri(ws_slug: str, mcp_slug: str, original_uri: str) -> str:
    """Advertise ``original_uri`` as ``gw.{ws}.{mcp}+{original_uri}``.

    Precondition: ``original_uri`` is namespaceable (see
    ``is_namespaceable_uri``); finalize filtering guarantees this for
    stored inventory. The original is preserved byte-for-byte after the
    first ``+``, template ``{vars}`` included.
    """
    return f"{_GW_SCHEME_PREFIX}{ws_slug}.{mcp_slug}+{original_uri}"


def parse_namespaced_uri(uri: str) -> ParsedResourceUri | None:
    """Parse a namespaced resource URI structurally, or None if malformed.

    The scheme token (before the first ``:``) is
    ``gw.{ws}.{mcp}+{orig_scheme}``: strip ``gw.``, split at the FIRST
    ``+`` (so an original scheme containing ``+`` survives), then split
    the left part on ``.`` into exactly two slugs, each matching the slug
    pattern ``[a-z0-9-]+``. The remainder after the first ``:`` is the
    original URI's post-scheme rest, byte-for-byte. No handle enumeration
    is needed -- the ``.`` separator makes the split unambiguous even for
    (``acme-eu``, ``db``) vs (``acme``, ``eu-db``).
    """
    if not uri.startswith(_GW_SCHEME_PREFIX):
        return None
    colon = uri.find(":")
    if colon < 0:
        return None
    body = uri[len(_GW_SCHEME_PREFIX) : colon]
    plus = body.find("+")
    if plus < 0:
        return None
    pair, orig_scheme = body[:plus], body[plus + 1 :]
    slugs = pair.split(".")
    if len(slugs) != 2:
        return None
    ws_slug, mcp_slug = slugs
    if _SLUG_RE.fullmatch(ws_slug) is None or _SLUG_RE.fullmatch(mcp_slug) is None:
        return None
    if _SCHEME_RE.fullmatch(orig_scheme) is None:
        return None
    return ParsedResourceUri(
        ws_slug=ws_slug,
        mcp_slug=mcp_slug,
        original_uri=f"{orig_scheme}:{uri[colon + 1 :]}",
    )


def strip_resource_namespace(namespaced_uri: str) -> str:
    """The downstream (original) URI inside a namespaced URI.

    This is the downstream subscribe/read key for T30b: subscriptions are
    keyed agent-side by the full namespaced URI and downstream by this
    stripped original. Raises ``InvalidResourceUriError`` with reason
    ``malformed`` for structurally invalid input.
    """
    parsed = parse_namespaced_uri(namespaced_uri)
    if parsed is None:
        raise InvalidResourceUriError(
            f"malformed namespaced resource URI: {namespaced_uri!r}",
            reason=REASON_MALFORMED,
        )
    return parsed.original_uri


# -- Prompt namespacing --------------------------------------------------------


@dataclass(frozen=True)
class ParsedPromptName:
    """Structural parse of a gateway-namespaced prompt name."""

    ws_slug: str
    mcp_slug: str
    original_name: str


def namespace_prompt_name(ws_slug: str, mcp_slug: str, prompt_name: str) -> str:
    """Advertise a prompt as ``{ws}__{mcp}__{prompt}`` (the tools scheme)."""
    return f"{ws_slug}__{mcp_slug}__{prompt_name}"


def parse_namespaced_prompt_name(name: str) -> ParsedPromptName | None:
    """Parse a namespaced prompt name by its first two ``__`` separators.

    Slugs never contain ``__``, so first-two split is unambiguous and the
    downstream prompt name may itself contain ``__``. Returns None when
    the structure or either slug is invalid, or the original name is
    empty.
    """
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    ws_slug, mcp_slug, original_name = parts
    if _SLUG_RE.fullmatch(ws_slug) is None or _SLUG_RE.fullmatch(mcp_slug) is None:
        return None
    if not original_name:
        return None
    return ParsedPromptName(ws_slug=ws_slug, mcp_slug=mcp_slug, original_name=original_name)


def strip_prompt_namespace(namespaced_name: str) -> str:
    """The downstream (native) prompt name inside a namespaced name."""
    parsed = parse_namespaced_prompt_name(namespaced_name)
    if parsed is None:
        raise InvalidPromptNameError(
            f"malformed namespaced prompt name: {namespaced_name!r}",
            reason=REASON_MALFORMED,
        )
    return parsed.original_name


# -- Tool namespacing ---------------------------------------------------------

# Gateway-visible tool names are `{ws}__{mcp}__{tool}`; the advertised name
# must stay within the MCP wire limit.
MAX_NAMESPACED_TOOL_NAME_LEN = 128


@dataclass(frozen=True)
class ParsedToolName:
    """Structural parse of a gateway-namespaced tool name."""

    ws_slug: str
    mcp_slug: str
    original_name: str


def namespace_tool_name(ws_slug: str, mcp_slug: str, tool_name: str) -> str:
    """Advertise a tool as `{ws}__{mcp}__{tool}`."""
    return f"{ws_slug}__{mcp_slug}__{tool_name}"


def parse_namespaced_tool_name(name: str) -> ParsedToolName | None:
    """Parse a namespaced tool name by its first two `__` separators.

    Slugs never contain `__`, so the first-two split is unambiguous and the
    downstream tool name may itself contain `__`. Returns None when the
    structure or either slug is invalid, or the original name is empty.
    """
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    ws_slug, mcp_slug, original_name = parts
    if _SLUG_RE.fullmatch(ws_slug) is None or _SLUG_RE.fullmatch(mcp_slug) is None:
        return None
    if not original_name:
        return None
    return ParsedToolName(ws_slug=ws_slug, mcp_slug=mcp_slug, original_name=original_name)


# -- Template matching ----------------------------------------------------------


def template_matches(uri_template: str, uri: str) -> bool:
    """Whether ``uri`` matches a resource template's ``{var}`` pattern.

    Each ``{var}`` (name ``[A-Za-z0-9_]+``) matches one or more non-``/``
    characters; all literal text must match byte-for-byte and the whole
    URI must match. A template with malformed braces (unclosed, empty, or
    otherwise non-variable ``{...}``) never matches -- fail-closed.
    Matching always runs on the stripped original URI against the owner
    handle's templates (T29 section 4.2a).
    """
    parts: list[str] = []
    pos = 0
    for match in _TEMPLATE_VAR_RE.finditer(uri_template):
        literal = uri_template[pos : match.start()]
        if "{" in literal or "}" in literal:
            return False
        if _TEMPLATE_VAR_NAME_RE.fullmatch(match.group(1)) is None:
            return False
        parts.append(re.escape(literal))
        parts.append(r"[^/]+")
        pos = match.end()
    tail = uri_template[pos:]
    if "{" in tail or "}" in tail:
        return False
    parts.append(re.escape(tail))
    return re.fullmatch("".join(parts), uri) is not None


def uri_matches_inventory(
    original_uri: str, static_uris: Iterable[str], uri_templates: Iterable[str]
) -> bool:
    """Whether a stripped original URI is in an owner's captured inventory.

    Phase-1 rule (T29 section 4.1/G20): the URI is visible through an
    owner handle when it is one of the handle's advertised static
    resources or matches one of its templates. Grant/workspace gating
    is the caller's job; this is the pure inventory half.
    """
    if original_uri in set(static_uris):
        return True
    return any(template_matches(template, original_uri) for template in uri_templates)


# -- Downstream capture ---------------------------------------------------------


class PrimitivesSession(Protocol):
    """The ClientSession slice capture needs (structural; fakes qualify)."""

    @property
    def server_capabilities(self) -> types.ServerCapabilities | None: ...

    async def list_resources(
        self, *, params: types.PaginatedRequestParams | None = None
    ) -> types.ListResourcesResult: ...

    async def list_resource_templates(
        self, *, params: types.PaginatedRequestParams | None = None
    ) -> types.ListResourceTemplatesResult: ...

    async def list_prompts(
        self, *, params: types.PaginatedRequestParams | None = None
    ) -> types.ListPromptsResult: ...


class PrimitivesCaptureLimitError(ValueError):
    """A downstream list walk exceeded its bound or repeated a cursor.

    Recorded verbatim (truncated) as the primitive's capture-failure
    reason on the handle: exceeding the bound degrades that primitive to
    unavailable instead of silently truncating its inventory.
    """


@dataclass
class PrimitivesCapture:
    """One downstream primitives snapshot (definitions only, no contents)."""

    server_capabilities: types.ServerCapabilities | None = None
    resources: list[types.Resource] = field(default_factory=list)
    resource_templates: list[types.ResourceTemplate] = field(default_factory=list)
    prompts: list[types.Prompt] = field(default_factory=list)
    # Per-primitive degrade reasons ("capabilities" | "resources" |
    # "resource_templates" | "prompts"); empty when fully captured. A
    # primitive that was simply not advertised is absent from this dict.
    errors: dict[str, str] = field(default_factory=dict)
    # Downstream list-result cache hints (2026-07-28 ttlMs/cacheScope on
    # ListResourcesResult / ListResourceTemplatesResult): TTL is the minimum
    # across walked pages (None = no page declared one), scope the first
    # declared scope. Serving aggregates these over contributing handles
    # (T30b, T27a semantics) and forces its own scope to private.
    resources_ttl_ms: int | None = None
    resources_cache_scope: str | None = None
    resource_templates_ttl_ms: int | None = None
    resource_templates_cache_scope: str | None = None


async def _fetch_all_pages(
    fetch_page: Callable[..., Awaitable[Any]],
    *,
    attribute: str,
    label: str,
    max_items: int,
    max_pages: int,
) -> list[Any]:
    """Walk one downstream paginated list to completion.

    Follows ``nextCursor`` until None, guarding against a cursor that
    repeats (broken/hostile downstream loop), the total item bound, and
    the page/request bound (zero-item pages with ever-fresh cursors
    terminate via the page bound). Raises
    ``PrimitivesCaptureLimitError`` on any of them -- the caller
    degrades that primitive rather than keeping a partial list.
    """
    items, _ttl_ms, _scope = await _fetch_all_pages_with_hints(
        fetch_page, attribute=attribute, label=label, max_items=max_items, max_pages=max_pages
    )
    return items


async def _fetch_all_pages_with_hints(
    fetch_page: Callable[..., Awaitable[Any]],
    *,
    attribute: str,
    label: str,
    max_items: int,
    max_pages: int,
) -> tuple[list[Any], int | None, str | None]:
    """Walk-all-pages plus cache hints (min TTL across pages, first scope).

    Hints travel only on modern-era results; a legacy result (or a result
    without the attributes) yields None hints -- the serving aggregate
    treats a missing hint as immediately stale, exactly like tools/list.
    """
    items: list[Any] = []
    ttl_ms: int | None = None
    cache_scope: str | None = None
    seen_cursors: set[str] = set()
    cursor: str | None = None
    pages_walked = 0
    while True:
        params = types.PaginatedRequestParams(cursor=cursor) if cursor is not None else None
        result = await fetch_page(params=params)
        page_ttl = getattr(result, "ttl_ms", None)
        if isinstance(page_ttl, int):
            ttl_ms = page_ttl if ttl_ms is None else min(ttl_ms, page_ttl)
        if cache_scope is None:
            page_scope = getattr(result, "cache_scope", None)
            if isinstance(page_scope, str) and page_scope:
                cache_scope = page_scope
        pages_walked += 1
        if pages_walked > max_pages:
            raise PrimitivesCaptureLimitError(
                f"{label} capture exceeded the bound of {max_pages} pages; "
                "pagination aborted and the inventory is unavailable"
            )
        items.extend(getattr(result, attribute))
        if len(items) > max_items:
            raise PrimitivesCaptureLimitError(
                f"{label} capture exceeded the bound of {max_items} items; "
                "pagination aborted and the inventory is unavailable"
            )
        cursor = result.next_cursor
        if not cursor:
            return items, ttl_ms, cache_scope
        if cursor in seen_cursors:
            raise PrimitivesCaptureLimitError(
                f"{label} capture aborted: downstream repeated pagination cursor {cursor!r:.80}"
            )
        seen_cursors.add(cursor)


def _failure_reason(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


async def capture_primitives(
    session: PrimitivesSession,
    *,
    max_items_per_list: int = PRIMITIVES_CAPTURE_MAX_ITEMS_PER_LIST,
    max_pages_per_list: int = PRIMITIVES_CAPTURE_MAX_PAGES,
) -> PrimitivesCapture:
    """Snapshot one downstream's capabilities + primitive inventories.

    Reads ``session.server_capabilities`` (populated by the connect-time
    discover/initialize negotiation) and fetches each advertised list to
    completion. Failures degrade per primitive: the failed list comes
    back empty with a recorded reason in ``errors`` -- never dropped
    silently, and never allowed to fail the surrounding connect/refresh
    (tool serving is unaffected). Unknown capabilities (None, or the
    property raising) are treated as not-advertised for serving, with the
    reason recorded under ``"capabilities"``. Cancellation propagates.
    """
    capture = PrimitivesCapture()
    try:
        capture.server_capabilities = session.server_capabilities
    except Exception as exc:  # noqa: BLE001 - a capabilities read must not fail capture
        capture.errors["capabilities"] = _failure_reason(exc)
        logger.warning(
            "primitives capability capture failed; treated as not advertised",
            exc_info=True,
        )
        return capture
    caps = capture.server_capabilities
    if caps is None:
        capture.errors["capabilities"] = (
            "server capabilities unavailable at capture; treated as not advertised"
        )
        return capture

    if caps.resources is not None:
        for key, label, fetch, attribute in (
            ("resources", "resources", session.list_resources, "resources"),
            (
                "resource_templates",
                "resource templates",
                session.list_resource_templates,
                "resource_templates",
            ),
        ):
            try:
                fetched, hint_ttl_ms, hint_scope = await _fetch_all_pages_with_hints(
                    fetch,
                    attribute=attribute,
                    label=label,
                    max_items=max_items_per_list,
                    max_pages=max_pages_per_list,
                )
            except Exception as exc:  # noqa: BLE001 - per-primitive degrade, see docstring
                capture.errors[key] = _failure_reason(exc)
                logger.warning("primitives %s capture failed; degrading", label, exc_info=True)
            else:
                setattr(capture, key, list(fetched))
                if key == "resources":
                    capture.resources_ttl_ms = hint_ttl_ms
                    capture.resources_cache_scope = hint_scope
                else:
                    capture.resource_templates_ttl_ms = hint_ttl_ms
                    capture.resource_templates_cache_scope = hint_scope

    if caps.prompts is not None:
        try:
            fetched_prompts = await _fetch_all_pages(
                session.list_prompts,
                attribute="prompts",
                label="prompts",
                max_items=max_items_per_list,
                max_pages=max_pages_per_list,
            )
        except Exception as exc:  # noqa: BLE001 - per-primitive degrade, see docstring
            capture.errors["prompts"] = _failure_reason(exc)
            logger.warning("primitives prompts capture failed; degrading", exc_info=True)
        else:
            capture.prompts = list(fetched_prompts)

    return capture
