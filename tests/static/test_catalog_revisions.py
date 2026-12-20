"""Staged catalog revisions (T25a): service-free rules + migration shape.

The DB-bound lifecycle (stage/promote/rollback against real rows) lives in
``tests/e2e/test_catalog_revisions.py``; here the pure resolution, hash,
preflight, diff and HITL-impact rules are pinned without Postgres, plus the
Alembic chain/model shape for 0006 (the e2e migration suite proves
empty->head schema parity against a real database in CI).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from mcp_gateway.db import models
from mcp_gateway.db.base import Base
from mcp_gateway.mcps.catalog import EnvVarSpec, McpCatalogEntry, entry_hash, load_catalog
from mcp_gateway.mcps.catalog_revisions import (
    build_snapshot_payload,
    diff_snapshots,
    preflight_snapshot,
    snapshot_hash,
    snapshot_item,
    summarize_hitl_impact,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIGEST = "sha256:" + "a" * 64


def _entry(
    key: str,
    *,
    image: str = f"example/test:v1@{_DIGEST}",
    name: str | None = None,
    network: str | None = None,
    transport: str = "stdio",
    container_port: int | None = None,
    env: tuple[EnvVarSpec, ...] = (),
    source: str = "builtin",
) -> McpCatalogEntry:
    entry = McpCatalogEntry(
        key=key,
        name=name or key.title(),
        description="",
        image=image,
        network=network,
        transport=transport,
        container_port=container_port,
        env=env,
        source=source,
    )
    return replace(entry, seed_hash=entry_hash(entry))


def _payload(entry: McpCatalogEntry) -> dict:
    return snapshot_item(entry, source=entry.source, seed_hash=entry.seed_hash)


def _by_key(payload: list[dict]) -> dict[str, dict]:
    return {item["key"]: item for item in payload}


# -- snapshot resolution (seed-once semantics, staged) -----------------------


def test_fresh_install_resolution_is_exactly_the_shipped_catalog() -> None:
    shipped = {"alpha": _entry("alpha"), "beta": _entry("beta")}
    payload = build_snapshot_payload(shipped=shipped, live={}, tombstoned_keys=set())
    assert [item["key"] for item in payload] == ["alpha", "beta"]
    assert all(item["source"] == "builtin" for item in payload)


def test_tombstoned_shipped_key_stays_absent() -> None:
    shipped = {"alpha": _entry("alpha")}
    payload = build_snapshot_payload(shipped=shipped, live={}, tombstoned_keys={"alpha"})
    assert payload == []


def test_untouched_builtin_follows_shipped_update() -> None:
    live_entry = _entry("alpha", image="example/test:v1@" + _DIGEST)
    shipped_entry = _entry("alpha", image="example/test:v2@" + "b" * 64)
    payload = build_snapshot_payload(
        shipped={"alpha": shipped_entry}, live={"alpha": live_entry}, tombstoned_keys=set()
    )
    assert payload[0]["image"] == shipped_entry.image
    assert payload[0]["seed_hash"] == shipped_entry.seed_hash


def test_drifted_builtin_is_preserved_over_shipped() -> None:
    live_entry = replace(
        _entry("alpha", image="example/test:v1@" + _DIGEST), name="Locally customized"
    )
    shipped_entry = _entry("alpha", image="example/test:v2@" + "b" * 64)
    payload = build_snapshot_payload(
        shipped={"alpha": shipped_entry}, live={"alpha": live_entry}, tombstoned_keys=set()
    )
    assert payload[0]["name"] == "Locally customized"
    assert payload[0]["image"] == live_entry.image


def test_removed_from_shipped_untouched_builtin_is_absent_but_custom_kept() -> None:
    untouched = _entry("old-builtin")
    drifted = replace(_entry("drifted-builtin"), name="Mine")
    custom = _entry("my-custom", source="custom")
    payload = build_snapshot_payload(
        shipped={},
        live={
            "old-builtin": untouched,
            "drifted-builtin": drifted,
            "my-custom": custom,
        },
        tombstoned_keys=set(),
    )
    assert [item["key"] for item in payload] == ["drifted-builtin", "my-custom"]


def test_snapshot_hash_is_deterministic_and_content_sensitive() -> None:
    alpha = _payload(_entry("alpha"))
    beta = _payload(_entry("beta"))
    assert snapshot_hash([alpha, beta]) == snapshot_hash([alpha, beta])
    changed = _payload(_entry("alpha", image="example/test:v2@" + "b" * 64))
    assert snapshot_hash([alpha, beta]) != snapshot_hash([changed, beta])


# -- preflight ----------------------------------------------------------------


def test_preflight_accepts_the_shipped_catalog() -> None:
    payload = [
        snapshot_item(entry, source="builtin", seed_hash=entry.seed_hash)
        for entry in load_catalog().values()
    ]
    result = preflight_snapshot(payload)
    assert result.ok, result.errors


def test_preflight_rejects_invalid_image_with_reason() -> None:
    bad = _entry("bad-image", image="--privileged", source="custom")
    result = preflight_snapshot([_payload(bad)])
    assert not result.ok
    assert any("bad-image" in error for error in result.errors)


def test_preflight_rejects_disallowed_network() -> None:
    bad = _entry("bad-net", network="host", source="custom")
    result = preflight_snapshot([_payload(bad)])
    assert not result.ok
    assert any("bad-net" in error and "network" in error for error in result.errors)


def test_preflight_rejects_http_on_egress_tier() -> None:
    bad = _entry(
        "bad-http", network="egress", transport="http", container_port=8080, source="custom"
    )
    result = preflight_snapshot([_payload(bad)])
    assert not result.ok
    assert any("bad-http" in error for error in result.errors)


def test_preflight_accepts_proxied_stdio_entry() -> None:
    good = _entry("proxied-ok", network="proxied", source="custom")
    result = preflight_snapshot([_payload(good)])
    assert result.ok, result.errors


def test_preflight_digest_pin_applies_to_builtin_only() -> None:
    floating_builtin = _entry("float-builtin", image="example/test:latest")
    result = preflight_snapshot([_payload(floating_builtin)])
    assert not result.ok
    assert any("float-builtin" in error and "digest" in error for error in result.errors)

    floating_custom = _entry("float-custom", image="example/test:latest", source="custom")
    assert preflight_snapshot([_payload(floating_custom)]).ok


def test_preflight_rejects_duplicate_keys() -> None:
    entry = _payload(_entry("alpha"))
    result = preflight_snapshot([entry, dict(entry)])
    assert not result.ok
    assert any("duplicate" in error for error in result.errors)


def test_preflight_rejects_env_default_referencing_undeclared_var() -> None:
    entry = _entry(
        "bad-env",
        env=(EnvVarSpec(name="TOKEN", default="${NEVER_DECLARED}"),),
        source="custom",
    )
    result = preflight_snapshot([_payload(entry)])
    assert not result.ok
    assert any("bad-env" in error and "NEVER_DECLARED" in error for error in result.errors)


# -- diff ---------------------------------------------------------------------


def test_diff_added_removed_changed_with_field_and_env_summary() -> None:
    token_v1 = EnvVarSpec(name="TOKEN", required=True, secret=True)
    token_v2 = EnvVarSpec(name="TOKEN", required=False, secret=True)
    extra = EnvVarSpec(name="EXTRA", required=False, default="x")
    base = [
        _payload(_entry("keep")),
        _payload(_entry("gone")),
        _payload(
            _entry(
                "alpha",
                image="example/test:v1@" + _DIGEST,
                env=(token_v1, EnvVarSpec(name="OLD_ONLY")),
            )
        ),
    ]
    candidate = [
        _payload(_entry("keep")),
        _payload(_entry("fresh")),
        _payload(
            _entry(
                "alpha",
                image="example/test:v2@" + "b" * 64,
                network="egress",
                env=(token_v2, extra),
            )
        ),
    ]
    diff = diff_snapshots(base, candidate)
    assert diff["added"] == ["fresh"]
    assert diff["removed"] == ["gone"]
    assert [c["key"] for c in diff["changed"]] == ["alpha"]
    changed = diff["changed"][0]
    assert changed["fields"]["image"]["to"].startswith("example/test:v2@")
    assert changed["fields"]["network"] == {"from": None, "to": "egress"}
    assert changed["env_changes"] == {
        "added": ["EXTRA"],
        "removed": ["OLD_ONLY"],
        "changed": ["TOKEN"],
    }
    assert _by_key(candidate)["keep"]["key"] == "keep"  # unchanged produces no diff entry


# -- HITL impact ----------------------------------------------------------------


def test_hitl_impact_lists_changed_and_removed_excludes_unchanged() -> None:
    diff = {
        "added": ["fresh"],
        "removed": ["gone"],
        "changed": [{"key": "alpha", "fields": {}, "env_changes": {}}],
    }
    grant_rows = [
        # whole-tool hitl grant on the changed MCP
        {
            "catalog_key": "alpha",
            "mcp_id": 1,
            "mcp_name": "alpha-mcp",
            "policy_id": 10,
            "tool_name": "delete_everything",
            "tool_class": None,
        },
        # class grant (T17) on the changed MCP
        {
            "catalog_key": "alpha",
            "mcp_id": 1,
            "mcp_name": "alpha-mcp",
            "policy_id": 11,
            "tool_name": None,
            "tool_class": "destructive",
        },
        # hitl grant on the removed MCP
        {
            "catalog_key": "gone",
            "mcp_id": 2,
            "mcp_name": "gone-mcp",
            "policy_id": 10,
            "tool_name": "*",
            "tool_class": None,
        },
        # hitl grant on an unchanged MCP: must be excluded
        {
            "catalog_key": "keep",
            "mcp_id": 3,
            "mcp_name": "keep-mcp",
            "policy_id": 10,
            "tool_name": "read_thing",
            "tool_class": None,
        },
    ]
    impact = summarize_hitl_impact(diff, grant_rows)
    assert [(i["catalog_key"], i["change"]) for i in impact] == [
        ("alpha", "changed"),
        ("gone", "removed"),
    ]
    alpha_grants = impact[0]["grants"]
    assert {"policy_id": 11, "tool_name": None, "tool_class": "destructive"} in alpha_grants
    assert impact[1]["mcp_name"] == "gone-mcp"


# -- migration shape ----------------------------------------------------------


def test_catalog_revision_migration_chain_and_shape() -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0009"]
    revision = script.get_revision("0006")
    assert revision.down_revision == "0005"
    assert script.get_revision("0007").down_revision == "0006"

    table = Base.metadata.tables["mcp_catalog_revisions"]
    assert set(table.columns.keys()) == {
        "id",
        "content_hash",
        "snapshot",
        "source",
        "state",
        "preflight_errors",
        "diff",
        "hitl_impact",
        "promoted_at",
        "hitl_recheck_status",
        "hitl_recheck_at",
        "hitl_recheck_report",
        "created_at",
        "updated_at",
    }
    assert models.CatalogRevision.__tablename__ == "mcp_catalog_revisions"

    state_columns = models.CatalogState.__table__.columns
    for column_name in ("promoted_revision_id", "previous_promoted_revision_id"):
        column = state_columns[column_name]
        assert column.nullable
        fk_targets = {fk.column.table.name for fk in column.foreign_keys}
        assert fk_targets == {"mcp_catalog_revisions"}
