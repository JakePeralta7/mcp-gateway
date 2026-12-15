"""HITL post-promotion tool-diff re-check findings (T25b): pure computation.

At promote time the catalog store captures, per affected MCP, the running
tool name -> class map (class via T17 classify_tool_class on the manager
side) plus a snapshot of that MCP's policy grants, and persists them in the
pending re-check report on the revision row. After the manager reconcile
settles, the post-promotion tool map is compared against that pre-image
here and the findings are what operators act on:

(a) exact-name requires_hitl grants whose tool was removed/renamed by
    the new tool list (the grant is silently dead);
(b) class-grant HITL coverage changes (per-class tool counts under class
    grants, pre vs post);
(c) newly appearing tools that now match an existing wildcard/class/exact
    grant (coverage widened by an upstream change).

This module is pure (plain dicts in, plain dicts out) so the finding rules
are unit-testable without a database or a manager. Grant matching mirrors
proxy.rbac.permission_matches semantics (exact / class / whole-MCP
wildcard, T17). Recheck is detection + operator guidance only: it never
blocks a promotion (the promote has already applied by design).
"""

from __future__ import annotations

import copy
from typing import Any

RECHECK_PENDING = "pending"
RECHECK_COMPLETE = "complete"
RECHECK_UNAVAILABLE = "unavailable"

REPORT_VERSION = 1

EMPTY_SUMMARY: dict[str, int] = {
    "affected_mcp_count": 0,
    "flagged_mcp_count": 0,
    "unavailable_mcp_count": 0,
    "dead_hitl_grant_count": 0,
    "new_tools_under_grants_count": 0,
}


def _pending_mcp_entry(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "catalog_key": item.get("catalog_key"),
        "mcp_id": item.get("mcp_id"),
        "mcp_name": item.get("mcp_name"),
        "status": RECHECK_PENDING,
        "reason": None,
        "pre_tools": copy.deepcopy(item.get("tools")),
        "pre_reason": item.get("unavailable_reason"),
        "post_tools": None,
        "post_reason": None,
        "grants": copy.deepcopy(item.get("grants") or []),
        "removed_tools": [],
        "added_tools": [],
        "class_changed_tools": [],
        "dead_hitl_grants": [],
        "new_tools_under_grants": [],
        "class_coverage": [],
        "flagged": False,
    }


def build_pending_report(affected: list[dict[str, Any]], *, captured_at: str) -> dict[str, Any]:
    """Pending re-check report from promote-time captures (pre-images).

    ``affected`` items carry ``catalog_key``, ``mcp_id``, ``mcp_name``,
    ``tools`` (name -> class map, or ``None`` when no running handle was
    available), ``unavailable_reason`` (why ``tools`` is ``None``), and
    ``grants`` (the MCP's policy permissions at capture time).
    """
    mcps = [_pending_mcp_entry(item) for item in affected]
    summary = dict(EMPTY_SUMMARY)
    summary["affected_mcp_count"] = len(mcps)
    return {
        "version": REPORT_VERSION,
        "status": RECHECK_PENDING,
        "captured_at": captured_at,
        "completed_at": None,
        "affected_catalog_keys": sorted(
            {str(m["catalog_key"]) for m in mcps if m.get("catalog_key")}
        ),
        "mcps": mcps,
        "summary": summary,
    }


def _grant_kind(grant: dict[str, Any], tool_name: str, tool_class: str) -> str | None:
    """Grant-match kind for one tool, mirroring rbac.permission_matches."""
    perm_name = grant.get("tool_name")
    perm_class = grant.get("tool_class")
    if perm_name == "*":
        return "wildcard"
    if perm_name:
        return "exact" if perm_name == tool_name else None
    if perm_class is None:
        return "wildcard"
    return "class" if perm_class == tool_class else None


def _compute_findings(entry: dict[str, Any]) -> None:
    """Fill removed/added/class-change/coverage findings on one MCP entry."""
    pre: dict[str, str] = entry.get("pre_tools") or {}
    post: dict[str, str] = entry.get("post_tools") or {}
    grants: list[dict[str, Any]] = entry.get("grants") or []

    removed = sorted(set(pre) - set(post))
    added = sorted(set(post) - set(pre))
    removed_set = set(removed)
    entry["removed_tools"] = removed
    entry["added_tools"] = added
    entry["class_changed_tools"] = [
        {"tool_name": name, "from_class": pre[name], "to_class": post[name]}
        for name in sorted(set(pre) & set(post))
        if pre[name] != post[name]
    ]

    # (a) Exact-name HITL grants whose tool disappeared (removal or rename).
    entry["dead_hitl_grants"] = [
        {"policy_id": grant.get("policy_id"), "tool_name": grant.get("tool_name")}
        for grant in grants
        if grant.get("requires_hitl")
        and grant.get("tool_name")
        and grant.get("tool_name") != "*"
        and grant.get("tool_name") in removed_set
    ]

    # (c) New tools now matching an existing grant (any kind, HITL or not).
    new_under: list[dict[str, Any]] = []
    for tool_name in added:
        tool_class = post[tool_name]
        for grant in grants:
            kind = _grant_kind(grant, tool_name, tool_class)
            if kind is not None:
                new_under.append(
                    {
                        "tool_name": tool_name,
                        "tool_class": tool_class,
                        "policy_id": grant.get("policy_id"),
                        "requires_hitl": bool(grant.get("requires_hitl")),
                        "grant_kind": kind,
                    }
                )
    entry["new_tools_under_grants"] = new_under

    # (b) Per-class-grant coverage counts, pre vs post.
    coverage: list[dict[str, Any]] = []
    for grant in grants:
        if grant.get("tool_name") or not grant.get("tool_class"):
            continue
        tool_class = str(grant["tool_class"])
        pre_count = sum(1 for cls in pre.values() if cls == tool_class)
        post_count = sum(1 for cls in post.values() if cls == tool_class)
        coverage.append(
            {
                "tool_class": tool_class,
                "requires_hitl": bool(grant.get("requires_hitl")),
                "policy_id": grant.get("policy_id"),
                "pre_count": pre_count,
                "post_count": post_count,
                "delta": post_count - pre_count,
                "added_tools": [name for name in added if post[name] == tool_class],
                "removed_tools": [name for name in removed if pre[name] == tool_class],
            }
        )
    entry["class_coverage"] = coverage

    entry["flagged"] = bool(
        entry["dead_hitl_grants"]
        or entry["new_tools_under_grants"]
        or entry["class_changed_tools"]
        or any(
            item["delta"] != 0 or item["added_tools"] or item["removed_tools"] for item in coverage
        )
    )


def _summarize(mcps: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "affected_mcp_count": len(mcps),
        "flagged_mcp_count": sum(1 for m in mcps if m.get("flagged")),
        "unavailable_mcp_count": sum(1 for m in mcps if m.get("status") == RECHECK_UNAVAILABLE),
        "dead_hitl_grant_count": sum(len(m.get("dead_hitl_grants") or []) for m in mcps),
        "new_tools_under_grants_count": sum(
            len(m.get("new_tools_under_grants") or []) for m in mcps
        ),
    }


def complete_report(
    pending: dict[str, Any],
    post_maps: dict[int, tuple[dict[str, str] | None, str | None]],
    *,
    completed_at: str,
) -> dict[str, Any]:
    """Finalize a pending report with post-promotion tool maps.

    ``post_maps`` maps mcp_id -> (name -> class map, unavailable reason).
    An MCP whose pre-image or post map is unavailable is recorded per-MCP
    as unavailable with the reason (never a silent empty finding set);
    the overall status is unavailable when any affected MCP could not
    be compared, else complete. The input report is not mutated.
    """
    report = copy.deepcopy(pending or {})
    report.setdefault("version", REPORT_VERSION)
    report.setdefault("captured_at", None)
    report.setdefault("affected_catalog_keys", [])
    mcps: list[dict[str, Any]] = report.get("mcps") or []
    for entry in mcps:
        mcp_id = entry.get("mcp_id")
        found = post_maps.get(mcp_id) if isinstance(mcp_id, int) else None
        post_tools: dict[str, str] | None
        post_reason: str | None
        if found is None:
            post_tools, post_reason = None, "no post-promotion tool capture recorded"
        else:
            post_tools, post_reason = found
        entry["post_tools"] = copy.deepcopy(post_tools)
        entry["post_reason"] = post_reason
        pre_tools = entry.get("pre_tools")
        reasons: list[str] = []
        if pre_tools is None:
            reasons.append(
                "pre-promotion capture unavailable"
                + (f": {entry.get('pre_reason')}" if entry.get("pre_reason") else "")
            )
        if post_tools is None:
            reasons.append(
                "post-promotion capture unavailable" + (f": {post_reason}" if post_reason else "")
            )
        if reasons:
            entry["status"] = RECHECK_UNAVAILABLE
            entry["reason"] = "; ".join(reasons)
            entry["flagged"] = False
            continue
        entry["status"] = RECHECK_COMPLETE
        entry["reason"] = None
        _compute_findings(entry)
    report["mcps"] = mcps
    report["completed_at"] = completed_at
    report["summary"] = _summarize(mcps)
    report["status"] = (
        RECHECK_UNAVAILABLE
        if any(m.get("status") == RECHECK_UNAVAILABLE for m in mcps)
        else RECHECK_COMPLETE
    )
    return report
