"""Staged catalog revisions: snapshot resolution, preflight, diff (T25a).

A *revision* is an immutable snapshot of the resolved MCP catalog. The
resolution mirrors today's seed-once startup semantics exactly (see
``CatalogStore._seed_if_empty`` before T25a): shipped YAML presets are
``load_catalog()`` entries; database rows that have never existed are taken
from the shipped preset, tombstoned keys stay deleted, untouched builtin
rows follow the shipped preset (so a shipped update can finally flow), and
drifted/customized rows are preserved verbatim. The difference T25a makes
is *when* the resolved catalog goes live: capture stages it, and only an
explicit promote applies it to ``mcp_catalog_entries``.

This module is pure (no DB access) so the snapshot/diff/preflight rules are
unit-testable service-free; ``catalog_store`` owns persistence, the
promoted pointer, and apply-through-reconcile.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from mcp_gateway.mcps.catalog import (
    EGRESS_PROXY_URL,
    PROXY_LOOPBACK_NO_PROXY,
    McpCatalogEntry,
    apply_egress_proxy_env,
    entry_config,
    entry_hash,
    entry_payload,
    is_proxied_tier_network,
)
from mcp_gateway.mcps.diagnostics import missing_env_refs

SOURCE_STARTUP_SYNC = "startup-sync"
SOURCE_MANUAL = "manual"

STATE_STAGED = "staged"
STATE_PROMOTED = "promoted"
STATE_REJECTED = "rejected"
STATE_SUPERSEDED = "superseded"

#: Snapshot provenance keys stored alongside ``entry_payload`` fields. They
#: are stripped before ``CatalogEntryModel`` validation (extra=forbid).
SNAPSHOT_META_KEYS = ("source", "seed_hash")

_DIGEST_PIN_RE = re.compile(r"sha256:[0-9a-f]{64}")


def snapshot_item(entry: McpCatalogEntry, *, source: str, seed_hash: str | None) -> dict[str, Any]:
    """One snapshot entry: editable payload plus provenance meta."""
    return {**entry_payload(entry), "source": source, "seed_hash": seed_hash}


def _is_untouched_builtin(entry: McpCatalogEntry) -> bool:
    """Whether a live builtin row still matches its shipped seed fingerprint.

    Rows seeded before ``seed_hash`` existed carry ``None``; treat those as
    untouched so shipped updates still reach them (the seed_hash column has
    existed since the catalog moved to Postgres, so this is a belt-and-
    braces fallback, not a live-data path).
    """
    return entry.source == "builtin" and (
        entry.seed_hash is None or entry_hash(entry) == entry.seed_hash
    )


def build_snapshot_payload(
    *,
    shipped: dict[str, McpCatalogEntry],
    live: dict[str, McpCatalogEntry],
    tombstoned_keys: set[str],
) -> list[dict[str, Any]]:
    """Resolve the catalog snapshot exactly as startup seeding would today.

    - shipped key, tombstoned in the DB: absent (deletion stays deleted);
    - shipped key, live and drifted/custom: the live payload wins;
    - shipped key, live untouched builtin or never existed: shipped payload;
    - live key removed from shipped YAML: absent when it is an untouched
      builtin (the removal is staged), kept when drifted or custom.
    """
    items: dict[str, dict[str, Any]] = {}
    for key, shipped_entry in shipped.items():
        if key in tombstoned_keys:
            continue
        live_entry = live.get(key)
        if live_entry is not None and not _is_untouched_builtin(live_entry):
            items[key] = snapshot_item(
                live_entry, source=live_entry.source, seed_hash=live_entry.seed_hash
            )
        else:
            items[key] = snapshot_item(
                shipped_entry, source="builtin", seed_hash=shipped_entry.seed_hash
            )
    for key, live_entry in live.items():
        if key in shipped or key in tombstoned_keys:
            continue
        if _is_untouched_builtin(live_entry):
            continue
        items[key] = snapshot_item(
            live_entry, source=live_entry.source, seed_hash=live_entry.seed_hash
        )
    return [items[key] for key in sorted(items)]


def live_snapshot_payload(live: dict[str, McpCatalogEntry]) -> list[dict[str, Any]]:
    """Snapshot-shaped payload for the current live rows (diff baseline)."""
    return [
        snapshot_item(entry, source=entry.source, seed_hash=entry.seed_hash)
        for key, entry in sorted(live.items())
    ]


def snapshot_hash(payload: list[dict[str, Any]]) -> str:
    """Deterministic SHA-256 over the canonical (key-sorted) snapshot."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PreflightResult:
    """Outcome of validating a snapshot before any live mutation."""

    ok: bool
    errors: list[str]


def _image_tag(image: str) -> str | None:
    """Tag of ``repo[:tag][@digest]``; a tag only counts after the last ``/``."""
    without_digest = image.partition("@")[0]
    colon = without_digest.rfind(":")
    if colon > without_digest.rfind("/"):
        return without_digest[colon + 1 :]
    return None


def _digest_pin_error(key: str, image: str) -> str | None:
    """T21a rule for shipped (builtin) entries: explicit tag + sha256 pin."""
    digest = image.partition("@")[2] if "@" in image else ""
    if not _image_tag(image) or _DIGEST_PIN_RE.fullmatch(digest) is None:
        return (
            f"{key}: shipped image must carry an explicit tag and a "
            f"@sha256:<64 lowercase hex> digest pin (T21a): {image!r}"
        )
    return None


def preflight_snapshot(payload: list[dict[str, Any]]) -> PreflightResult:
    """Validate every snapshot entry with the existing write-path validators.

    Reuses, per entry: ``catalog_store.validate_and_build`` (which is
    ``CatalogEntryModel`` schema validation plus key format and env-name
    uniqueness -- the same rules as shipped YAML and the admin API, so
    network-tier allowlisting, http field rules, secret-default rejection
    and image/data_path validation all apply), ``entry_config`` (network
    tier *resolution*, incl. http+egress rejection), T24b proxied-env
    sanity via ``apply_egress_proxy_env``, the T21a digest-pin rule for
    builtin (shipped) entries, and env-default reference sanity via
    ``diagnostics.missing_env_refs``. No Docker, DB, or network access.
    """
    # Local import: catalog_store imports this module at top level.
    from mcp_gateway.mcps.catalog_store import validate_and_build

    errors: list[str] = []
    seen: set[str] = set()
    for item in payload:
        key = item.get("key")
        label = key if isinstance(key, str) and key else "<missing key>"
        if isinstance(key, str):
            if key in seen:
                errors.append(f"{label}: duplicate catalog key in snapshot")
                continue
            seen.add(key)
        entry_payload_only = {
            field: value for field, value in item.items() if field not in SNAPSHOT_META_KEYS
        }
        try:
            entry = validate_and_build(entry_payload_only)
        except Exception as exc:  # noqa: BLE001 - collect every entry's errors
            errors.append(f"{label}: {exc}")
            continue
        if item.get("source") == "builtin":
            pin_error = _digest_pin_error(entry.key, entry.image)
            if pin_error is not None:
                errors.append(pin_error)
        try:
            cfg = entry_config(entry)
        except Exception as exc:  # noqa: BLE001 - tier resolution failure is a rejection
            errors.append(f"{entry.key}: {exc}")
            continue
        if is_proxied_tier_network(cfg.network) and not cfg.disable_network and cfg.http is None:
            applied = apply_egress_proxy_env(cfg)
            if applied.env.get("HTTP_PROXY") != EGRESS_PROXY_URL or PROXY_LOOPBACK_NO_PROXY[
                0
            ] not in applied.env.get("NO_PROXY", ""):
                errors.append(
                    f"{entry.key}: proxied-tier env sanity failed "
                    "(egress proxy env not injected as required by T24b)"
                )
        declared = {spec.name for spec in entry.env}
        undeclared_refs = sorted(set(missing_env_refs(cfg.env)) - declared)
        if undeclared_refs:
            names = ", ".join(undeclared_refs)
            errors.append(f"{entry.key}: env default(s) reference undeclared variable(s): {names}")
    return PreflightResult(ok=not errors, errors=errors)


def diff_snapshots(base: list[dict[str, Any]], candidate: list[dict[str, Any]]) -> dict[str, Any]:
    """Field-level diff of candidate vs base, keyed by catalog key.

    Shape: ``{"added": [key], "removed": [key], "changed": [{"key": k,
    "fields": {field: {"from": old, "to": new}}, "env_changes": {"added":
    [name], "removed": [name], "changed": [name]}}]}``. Provenance meta
    (``source``/``seed_hash``) is excluded; env specs compare by name.
    """
    base_by_key = {item.get("key"): item for item in base}
    candidate_by_key = {item.get("key"): item for item in candidate}
    added = sorted(
        str(k) for k in candidate_by_key if isinstance(k, str) and k and k not in base_by_key
    )
    removed = sorted(
        str(k) for k in base_by_key if isinstance(k, str) and k and k not in candidate_by_key
    )
    changed: list[dict[str, Any]] = []
    for key in sorted(k for k in set(base_by_key) & set(candidate_by_key) if isinstance(k, str)):
        if not isinstance(key, str):
            continue
        old = base_by_key[key]
        new = candidate_by_key[key]
        fields: dict[str, Any] = {}
        for field in sorted(set(old) | set(new)):
            if field in (*SNAPSHOT_META_KEYS, "env", "key"):
                continue
            if old.get(field) != new.get(field):
                fields[field] = {"from": old.get(field), "to": new.get(field)}
        old_env = {spec.get("name"): spec for spec in old.get("env") or []}
        new_env = {spec.get("name"): spec for spec in new.get("env") or []}
        env_changes = {
            "added": sorted(n for n in new_env if n not in old_env),
            "removed": sorted(n for n in old_env if n not in new_env),
            "changed": sorted(n for n in set(old_env) & set(new_env) if old_env[n] != new_env[n]),
        }
        if fields or any(env_changes.values()):
            changed.append({"key": key, "fields": fields, "env_changes": env_changes})
    return {"added": added, "removed": removed, "changed": changed}


def summarize_hitl_impact(
    diff: dict[str, Any], grant_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """HITL-impact listing for MCPs changed/removed by a snapshot (T25a).

    ``grant_rows`` are ``requires_hitl`` policy permissions joined to their
    MCP (catalog_key, mcp_id, mcp_name, policy_id, tool_name, tool_class) --
    class grants (``tool_name`` null, ``tool_class`` set) included, matching
    ``proxy.rbac`` resolution (T17). Rows for unchanged keys are excluded.
    Reporting only: nothing here blocks a promote (T25b adds blocking).
    """
    change_by_key: dict[str, str] = {str(c["key"]): "changed" for c in diff.get("changed", [])}
    for key in diff.get("removed", []):
        change_by_key[str(key)] = "removed"
    grouped: dict[tuple[str, int, str], dict[str, Any]] = {}
    for row in grant_rows:
        catalog_key = row.get("catalog_key")
        if catalog_key not in change_by_key:
            continue
        group_key = (str(catalog_key), int(row["mcp_id"]), str(row.get("mcp_name") or ""))
        group = grouped.setdefault(
            group_key,
            {
                "catalog_key": group_key[0],
                "mcp_id": group_key[1],
                "mcp_name": group_key[2],
                "change": change_by_key[str(catalog_key)],
                "grants": [],
            },
        )
        group["grants"].append(
            {
                "policy_id": row.get("policy_id"),
                "tool_name": row.get("tool_name"),
                "tool_class": row.get("tool_class"),
            }
        )
    impact = [grouped[key] for key in sorted(grouped)]
    for group in impact:
        group["grants"].sort(
            key=lambda g: (g["policy_id"] or 0, g["tool_name"] or "", g["tool_class"] or "")
        )
    return impact
