"""HITL post-promotion re-check (T25b): pure finding computation + 0007 shape.

The DB-bound lifecycle (capture at promote, pending -> complete through
the manager seam, GET diff freshness) lives in
``tests/e2e/test_hitl_recheck.py``; here the finding rules are pinned
service-free against plain tool maps and grant snapshots.
"""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from mcp_gateway.db import models
from mcp_gateway.db.base import Base
from mcp_gateway.mcps.hitl_recheck import (
    RECHECK_COMPLETE,
    RECHECK_PENDING,
    RECHECK_UNAVAILABLE,
    build_pending_report,
    complete_report,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TS = "2026-12-15T00:00:00+00:00"


def _grant(
    policy_id: int,
    *,
    tool_name: str | None = None,
    tool_class: str | None = None,
    requires_hitl: bool = False,
) -> dict:
    return {
        "policy_id": policy_id,
        "tool_name": tool_name,
        "tool_class": tool_class,
        "requires_hitl": requires_hitl,
    }


def _pending(
    tools: dict[str, str] | None,
    grants: list[dict],
    *,
    reason: str | None = None,
    mcp_id: int = 1,
) -> dict:
    return build_pending_report(
        [
            {
                "catalog_key": "alpha",
                "mcp_id": mcp_id,
                "mcp_name": "alpha-mcp",
                "tools": tools,
                "unavailable_reason": reason,
                "grants": grants,
            }
        ],
        captured_at=_TS,
    )


def _complete(pending: dict, post: dict[str, str] | None, *, reason: str | None = None) -> dict:
    post_maps = {1: (post, reason)}
    return complete_report(pending, post_maps, completed_at=_TS)  # type: ignore[arg-type]


def test_pending_report_embeds_pre_image_and_grants() -> None:
    pending = _pending(
        {"read_x": "read"},
        [_grant(10, tool_name="read_x", requires_hitl=True)],
    )
    assert pending["status"] == RECHECK_PENDING
    assert pending["completed_at"] is None
    entry = pending["mcps"][0]
    assert entry["pre_tools"] == {"read_x": "read"}
    assert entry["post_tools"] is None
    assert entry["grants"][0]["tool_name"] == "read_x"
    assert pending["affected_catalog_keys"] == ["alpha"]


def test_removed_hitl_tool_flags_dead_grant() -> None:
    pending = _pending(
        {"delete_thing": "destructive", "read_x": "read"},
        [_grant(10, tool_name="delete_thing", requires_hitl=True)],
    )
    report = _complete(pending, {"read_x": "read"})
    assert report["status"] == RECHECK_COMPLETE
    entry = report["mcps"][0]
    assert entry["flagged"] is True
    assert entry["removed_tools"] == ["delete_thing"]
    assert entry["dead_hitl_grants"] == [{"policy_id": 10, "tool_name": "delete_thing"}]
    assert report["summary"]["dead_hitl_grant_count"] == 1
    # The pending input was not mutated by completion.
    assert pending["status"] == RECHECK_PENDING


def test_renamed_tool_is_removed_plus_added_and_flagged() -> None:
    pending = _pending(
        {"old_name": "write"},
        [_grant(10, tool_name="old_name", requires_hitl=True)],
    )
    report = _complete(pending, {"new_name": "write"})
    entry = report["mcps"][0]
    assert entry["removed_tools"] == ["old_name"]
    assert entry["added_tools"] == ["new_name"]
    assert entry["dead_hitl_grants"] == [{"policy_id": 10, "tool_name": "old_name"}]
    assert entry["flagged"] is True


def test_new_destructive_under_class_grant_flagged_with_coverage_delta() -> None:
    pending = _pending(
        {"read_x": "read"},
        [_grant(11, tool_class="destructive", requires_hitl=True)],
    )
    report = _complete(pending, {"read_x": "read", "wipe_all": "destructive"})
    entry = report["mcps"][0]
    assert entry["flagged"] is True
    coverage = entry["class_coverage"]
    assert len(coverage) == 1
    assert coverage[0]["tool_class"] == "destructive"
    assert coverage[0]["requires_hitl"] is True
    assert coverage[0]["pre_count"] == 0
    assert coverage[0]["post_count"] == 1
    assert coverage[0]["delta"] == 1
    assert coverage[0]["added_tools"] == ["wipe_all"]
    matches = entry["new_tools_under_grants"]
    assert matches == [
        {
            "tool_name": "wipe_all",
            "tool_class": "destructive",
            "policy_id": 11,
            "requires_hitl": True,
            "grant_kind": "class",
        }
    ]


def test_new_tool_under_wildcard_and_exact_grants_flagged() -> None:
    pending = _pending(
        {"read_x": "read"},
        [
            _grant(12, tool_name="*"),
            _grant(13, tool_name="brand_new"),
        ],
    )
    report = _complete(pending, {"read_x": "read", "brand_new": "write", "other": "read"})
    entry = report["mcps"][0]
    kinds = {
        (m["tool_name"], m["policy_id"]): m["grant_kind"] for m in entry["new_tools_under_grants"]
    }
    assert kinds[("brand_new", 12)] == "wildcard"
    assert kinds[("brand_new", 13)] == "exact"
    assert kinds[("other", 12)] == "wildcard"
    assert ("other", 13) not in kinds
    assert entry["flagged"] is True


def test_class_changed_tool_flagged() -> None:
    pending = _pending(
        {"promote_me": "read"},
        [_grant(11, tool_class="destructive")],
    )
    report = _complete(pending, {"promote_me": "destructive"})
    entry = report["mcps"][0]
    assert entry["class_changed_tools"] == [
        {"tool_name": "promote_me", "from_class": "read", "to_class": "destructive"}
    ]
    assert entry["flagged"] is True
    assert entry["class_coverage"][0]["delta"] == 1


def test_unchanged_mcp_not_flagged() -> None:
    pending = _pending(
        {"read_x": "read", "write_y": "write"},
        [
            _grant(10, tool_name="write_y", requires_hitl=True),
            _grant(11, tool_class="destructive", requires_hitl=True),
        ],
    )
    report = _complete(pending, {"read_x": "read", "write_y": "write"})
    entry = report["mcps"][0]
    assert report["status"] == RECHECK_COMPLETE
    assert entry["flagged"] is False
    assert entry["removed_tools"] == []
    assert entry["added_tools"] == []
    assert entry["dead_hitl_grants"] == []
    assert entry["new_tools_under_grants"] == []
    assert report["summary"]["flagged_mcp_count"] == 0


def test_unavailable_post_capture_recorded_never_silent() -> None:
    pending = _pending(
        {"read_x": "read"},
        [_grant(10, tool_name="read_x", requires_hitl=True)],
    )
    report = _complete(pending, None, reason="handle not connected (status=failed: boom)")
    assert report["status"] == RECHECK_UNAVAILABLE
    entry = report["mcps"][0]
    assert entry["status"] == RECHECK_UNAVAILABLE
    assert "post-promotion capture unavailable" in entry["reason"]
    assert "handle not connected" in entry["reason"]
    assert entry["pre_tools"] == {"read_x": "read"}
    assert report["summary"]["unavailable_mcp_count"] == 1


def test_unavailable_pre_capture_recorded_even_when_post_available() -> None:
    pending = _pending(
        None,
        [_grant(10, tool_name="read_x", requires_hitl=True)],
        reason="no running handle on this replica",
    )
    report = _complete(pending, {"read_x": "read"})
    assert report["status"] == RECHECK_UNAVAILABLE
    entry = report["mcps"][0]
    assert entry["status"] == RECHECK_UNAVAILABLE
    assert "pre-promotion capture unavailable" in entry["reason"]
    assert "no running handle" in entry["reason"]
    assert entry["post_tools"] == {"read_x": "read"}
    # No fabricated findings from an unknown pre-image.
    assert entry["added_tools"] == []
    assert entry["removed_tools"] == []


def test_empty_affected_completes_immediately() -> None:
    report = complete_report(build_pending_report([], captured_at=_TS), {}, completed_at=_TS)
    assert report["status"] == RECHECK_COMPLETE
    assert report["mcps"] == []
    assert report["summary"]["affected_mcp_count"] == 0


def test_missing_post_entry_is_unavailable_not_complete() -> None:
    pending = _pending({"read_x": "read"}, [])
    report = complete_report(pending, {}, completed_at=_TS)
    assert report["status"] == RECHECK_UNAVAILABLE
    assert "no post-promotion tool capture recorded" in report["mcps"][0]["reason"]


# -- migration shape ----------------------------------------------------------


def test_recheck_migration_chain_and_shape() -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0008"]
    assert script.get_revision("0008").down_revision == "0007"
    assert script.get_revision("0007").down_revision == "0006"
    assert script.get_revision("0006").down_revision == "0005"

    table = Base.metadata.tables["mcp_catalog_revisions"]
    for column_name in ("hitl_recheck_status", "hitl_recheck_at", "hitl_recheck_report"):
        assert column_name in table.columns
    assert not table.columns["hitl_recheck_status"].nullable
    assert table.columns["hitl_recheck_at"].nullable
    assert not table.columns["hitl_recheck_report"].nullable
    assert models.CatalogRevision.__tablename__ == "mcp_catalog_revisions"
