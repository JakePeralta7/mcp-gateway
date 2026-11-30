"""Hosted HTTP skill catalog API tests."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import clickhouse_connect
import pytest
from fastapi.testclient import TestClient

from mcp_gateway.config_notifier import ResourceNotifier
from mcp_gateway.db import session as db_session
from mcp_gateway.db.revisioned import SKILL_CATALOG_RESOURCE
from mcp_gateway.skills.catalog import SkillCatalogError, validate_and_build
from mcp_gateway.skills.catalog_store import (
    SkillCatalogRevisionConflict,
    SkillCatalogStore,
    reload_on_skill_catalog_notification,
    skill_catalog_store,
)
from tests.e2e.conftest import bootstrap_and_login, create_workspace, get_workspace


def _manifest(name: str = "git-release", description: str = "Prepare and verify a release.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nSkill body.\n"


def _payload(**overrides: object) -> dict:
    payload: dict = {
        "workspace_id": 1,
        "is_global": False,
        "name": "git-release",
        "description": "Prepare and verify a release.",
        "manifest": _manifest(),
        "files": [
            {
                "path": "references/release-policy.md",
                "content": "# Release policy\n\nShip only verified builds.\n",
            }
        ],
        "enabled": True,
    }
    payload.update(overrides)
    return payload


def _revision(client: TestClient) -> int:
    return client.get("/api/admin/skills").json()["revision"]


def _workspace_id(client: TestClient, name: str = "default") -> int:
    return int(get_workspace(client, name)["id"])


def _create(client: TestClient, **overrides: object) -> dict:
    resp = client.post(
        "/api/admin/skills",
        json=_payload(**overrides),
        params={"expected_revision": _revision(client)},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _catalog_path(mutation: dict) -> str:
    return urlsplit(mutation["catalog_url"]).path.rstrip("/")


def _audit_rows() -> list[dict[str, object]]:
    client = clickhouse_connect.get_client(
        host="127.0.0.1", port=8123, database="gateway_test"
    )
    try:
        result = client.query(
            "SELECT operation, details, dataset, category, action, object_type, "
            "object_id, object_name, workspace_id FROM audit_logs ORDER BY ts"
        )
        rows: list[dict[str, object]] = []
        for row in result.result_rows:
            raw_details = row[1]
            if isinstance(raw_details, str):
                try:
                    details = json.loads(raw_details)
                except json.JSONDecodeError:
                    details = {}
            elif isinstance(raw_details, dict):
                details = raw_details
            else:
                details = {}
            rows.append(
                {
                    "operation": str(row[0]),
                    "details": details,
                    "details_json": str(raw_details),
                    "dataset": str(row[2]),
                    "category": str(row[3]),
                    "action": str(row[4]),
                    "object_type": str(row[5]),
                    "object_id": row[6],
                    "object_name": row[7],
                    "workspace_id": row[8],
                }
            )
        return rows
    finally:
        client.close()


def test_skill_catalog_starts_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = client.get("/api/admin/skills").json()
    assert data["revision"] >= 1
    assert data["entries"] == []


def test_skill_catalog_crud_and_public_files(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(client)
    token = created["catalog_token"]
    path = _catalog_path(created)

    index = client.get(f"{path}/index.json")
    assert index.status_code == 200, index.text
    assert index.json() == {
        "skills": [
            {
                "name": "git-release",
                "version": created["version"],
                "files": ["SKILL.md", "references/release-policy.md"],
            }
        ]
    }
    assert index.headers["cache-control"] == "no-store"

    manifest = client.get(f"{path}/git-release/SKILL.md")
    assert manifest.status_code == 200
    assert manifest.text == _manifest()
    assert manifest.headers["content-type"] == "text/markdown; charset=utf-8"

    reference = client.get(f"{path}/git-release/references/release-policy.md")
    assert reference.status_code == 200
    assert "Ship only verified builds." in reference.text

    listed = client.get("/api/admin/skills").json()
    entry = listed["entries"][0]
    assert entry["token_hint"] == token[-4:]
    assert token not in json.dumps(entry)
    assert entry["catalog_url_masked"].endswith(f"{'*' * 12}{token[-4:]}/")

    single = client.get(f"/api/admin/skills/{entry['id']}").json()
    assert single["name"] == "git-release"
    assert len(single["files"]) == 1

    updated = client.put(
        f"/api/admin/skills/{entry['id']}",
        json={
            **single,
            "description": "Prepare a verified release.",
            "manifest": _manifest(description="Prepare a verified release."),
        },
        params={"expected_revision": listed["revision"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] != created["version"]
    assert "Prepare a verified release." in client.get(f"{path}/git-release/SKILL.md").text

    deleted = client.delete(
        f"/api/admin/skills/{entry['id']}",
        params={"expected_revision": updated.json()["revision"]},
    )
    assert deleted.status_code == 204, deleted.text
    assert client.get(f"{path}/index.json").status_code == 404

    # The tombstone survives an explicit snapshot reload.
    reloaded = client.post("/api/admin/skills/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert client.get("/api/admin/skills").json()["entries"] == []
    assert client.get(f"{path}/index.json").status_code == 404


def test_skill_catalog_version_bumps_for_each_file_change(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(client)
    path = _catalog_path(created)
    entry = client.get(f"/api/admin/skills/{created['id']}").json()
    first_version = entry["version"]

    description = "Prepare a verified release."
    updated_manifest = client.put(
        f"/api/admin/skills/{created['id']}",
        json={
            **entry,
            "description": description,
            "manifest": _manifest(description=description),
        },
        params={"expected_revision": _revision(client)},
    )
    assert updated_manifest.status_code == 200, updated_manifest.text
    second_version = updated_manifest.json()["version"]
    assert second_version != first_version

    entry = client.get(f"/api/admin/skills/{created['id']}").json()
    entry["files"][0]["content"] = "# Revised policy\n\nShip signed builds only.\n"
    updated_file = client.put(
        f"/api/admin/skills/{created['id']}",
        json=entry,
        params={"expected_revision": _revision(client)},
    )
    assert updated_file.status_code == 200, updated_file.text
    third_version = updated_file.json()["version"]
    assert third_version != second_version

    index = client.get(f"{path}/index.json").json()
    assert index["skills"][0]["version"] == third_version


def test_skill_catalog_file_content_types(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(
        client,
        files=[
            {"path": "references/policy.txt", "content": "Ship verified builds.\n"},
            {"path": "references/policy.json", "content": "{}\n"},
            {"path": "assets/raw.bin", "content": "raw bytes"},
        ],
    )
    path = _catalog_path(created)
    expected = {
        "SKILL.md": "text/markdown; charset=utf-8",
        "references/policy.txt": "text/plain; charset=utf-8",
        "references/policy.json": "application/json",
        "assets/raw.bin": "application/octet-stream",
    }
    for file_path, content_type in expected.items():
        response = client.get(f"{path}/git-release/{file_path}")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == content_type


def test_skill_catalog_serves_underscore_paths(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(
        client,
        files=[
            {"path": "rules/_sections.md", "content": "# Sections\n"},
            {"path": "rules/_template.md", "content": "# Template\n"},
        ],
    )
    path = _catalog_path(created)

    index = client.get(f"{path}/index.json")
    assert index.status_code == 200, index.text
    assert index.json()["skills"][0]["files"] == [
        "SKILL.md",
        "rules/_sections.md",
        "rules/_template.md",
    ]
    for file_path, content in {
        "rules/_sections.md": "Sections",
        "rules/_template.md": "Template",
    }.items():
        response = client.get(f"{path}/git-release/{file_path}")
        assert response.status_code == 200, response.text
        assert content in response.text


def test_skill_catalog_never_returns_full_token_after_create(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(client)
    token = created["catalog_token"]
    listed = client.get("/api/admin/skills").json()
    single = client.get(f"/api/admin/skills/{created['id']}").json()

    assert token not in json.dumps(listed)
    assert token not in json.dumps(single)
    assert token not in single["catalog_url_masked"]

    updated = client.put(
        f"/api/admin/skills/{created['id']}",
        json=single,
        params={"expected_revision": listed["revision"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["catalog_token"] is None
    assert updated.json()["catalog_url"] is None
    assert token not in updated.text


def test_skill_catalog_uses_expected_revision(client: TestClient) -> None:
    bootstrap_and_login(client)
    initial = _revision(client)
    created = _create(client)
    assert created["revision"] == initial + 1

    stale = client.post(
        "/api/admin/skills",
        json=_payload(name="other-skill", manifest=_manifest("other-skill")),
        params={"expected_revision": initial},
    )
    assert stale.status_code == 409, stale.text

    listed = client.get("/api/admin/skills").json()
    entry = listed["entries"][0]
    fresh = client.put(
        f"/api/admin/skills/{entry['id']}",
        json=entry,
        params={"expected_revision": listed["revision"]},
    )
    assert fresh.status_code == 200, fresh.text


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"name": "BadName"}, "name"),
        ({"name": "bad_name"}, "name"),
        ({"description": "   "}, "blank"),
        ({"workspace_id": None}, "workspace_id"),
        ({"is_global": []}, "is_global"),
        ({"manifest": None}, "manifest"),
        ({"manifest": "# No frontmatter"}, "frontmatter"),
        (
            {"manifest": _manifest("mismatch", "Prepare and verify a release.")},
            "must match",
        ),
        (
            {
                "files": [
                    {"path": "../secret.md", "content": "secret"},
                ]
            },
            "file paths",
        ),
        (
            {
                "files": [
                    {"path": "SKILL.md", "content": "duplicate"},
                ]
            },
            "manifest",
        ),
        (
            {
                "files": [
                    {"path": "docs/note.md", "content": "one"},
                    {"path": "docs/note.md", "content": "two"},
                ]
            },
            "duplicate",
        ),
    ],
)
def test_skill_catalog_validates_input(
    client: TestClient, overrides: dict, message: str
) -> None:
    bootstrap_and_login(client)
    resp = client.post(
        "/api/admin/skills",
        json=_payload(**overrides),
        params={"expected_revision": _revision(client)},
    )
    assert resp.status_code in (400, 422), resp.text
    assert message in resp.text


def test_skill_catalog_rejects_unknown_fields(client: TestClient) -> None:
    bootstrap_and_login(client)
    payload = _payload()
    payload["unexpected"] = True
    resp = client.post(
        "/api/admin/skills",
        json=payload,
        params={"expected_revision": _revision(client)},
    )
    assert resp.status_code in (400, 422), resp.text


def test_skill_catalog_enforces_file_and_size_limits() -> None:
    files = [{"path": f"docs/file-{index}.md", "content": "x"} for index in range(512)]
    with pytest.raises(SkillCatalogError, match="at most 512 files"):
        validate_and_build(_payload(files=files))

    huge = _payload(files=[{"path": "docs/huge.md", "content": "x" * (16 * 1024 * 1024)}])
    with pytest.raises(SkillCatalogError, match="byte limit"):
        validate_and_build(huge)


def test_skill_catalog_disabled_token_returns_404(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(client)
    path = _catalog_path(created)
    entry = client.get("/api/admin/skills").json()["entries"][0]

    disabled = client.put(
        f"/api/admin/skills/{entry['id']}",
        json={**entry, "enabled": False},
        params={"expected_revision": _revision(client)},
    )
    assert disabled.status_code == 200, disabled.text
    index = client.get(f"{path}/index.json")
    assert index.status_code == 200, index.text
    assert index.json() == {"skills": []}
    assert client.get(f"{path}/git-release/SKILL.md").status_code == 404
    assert client.get("/.well-known/skills/not-a-real-token/index.json").status_code == 404


def test_skill_catalog_token_rotation_invalidates_old_url(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _create(client)
    old_path = _catalog_path(created)
    listed = client.get("/api/admin/skills").json()
    entry = listed["entries"][0]

    rotated = client.post(
        f"/api/admin/skills/{entry['id']}/rotate-token",
        params={"expected_revision": listed["revision"]},
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["catalog_token"] != created["catalog_token"]
    assert client.get(f"{old_path}/index.json").status_code == 404
    assert client.get(f"{_catalog_path(rotated.json())}/index.json").status_code == 200


def test_skill_catalog_shares_one_url_for_a_scope(client: TestClient) -> None:
    bootstrap_and_login(client)
    first = _create(client, is_global=True)
    second = _create(
        client,
        is_global=True,
        name="docs-review",
        description="Review documentation.",
        manifest=_manifest("docs-review", "Review documentation."),
        files=[],
    )

    assert second["catalog_token"] == first["catalog_token"]
    assert second["catalog_url"] == first["catalog_url"]
    path = _catalog_path(first)
    index = client.get(f"{path}/index.json")
    assert [skill["name"] for skill in index.json()["skills"]] == [
        "docs-review",
        "git-release",
    ]
    assert client.get(f"{path}/docs-review/SKILL.md").status_code == 200

    listed = client.get("/api/admin/skills").json()
    assert len(listed["catalogs"]) == 1
    catalog_summary = listed["catalogs"][0]
    assert catalog_summary["workspace_id"] is None
    assert catalog_summary["entry_id"] in {first["id"], second["id"]}
    assert catalog_summary["skill_count"] == 2
    assert catalog_summary["enabled_skill_count"] == 2
    assert catalog_summary["token_hint"] == first["catalog_token"][-4:]


def test_workspace_catalog_includes_global_skills(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace = create_workspace(client, "skills-scope-ws")
    global_skill = _create(client, is_global=True)
    assert global_skill["workspace_id"] == _workspace_id(client)
    assert client.get(f"/api/admin/skills/{global_skill['id']}").json()["is_global"] is True
    workspace_skill = _create(
        client,
        workspace_id=workspace["id"],
        name="ws-release",
        description="Workspace release helper.",
        manifest=_manifest("ws-release", "Workspace release helper."),
        files=[],
    )

    assert workspace_skill["catalog_token"] != global_skill["catalog_token"]
    workspace_path = _catalog_path(workspace_skill)
    global_path = _catalog_path(global_skill)
    workspace_names = [
        skill["name"] for skill in client.get(f"{workspace_path}/index.json").json()["skills"]
    ]
    global_names = [
        skill["name"] for skill in client.get(f"{global_path}/index.json").json()["skills"]
    ]
    assert workspace_names == ["git-release", "ws-release"]
    assert global_names == ["git-release"]
    assert client.get(f"{workspace_path}/git-release/SKILL.md").status_code == 200
    assert client.get(f"{global_path}/ws-release/SKILL.md").status_code == 404

    catalogs = client.get("/api/admin/skills").json()["catalogs"]
    assert len(catalogs) == 2
    global_catalog = next(item for item in catalogs if item["workspace_id"] is None)
    scoped = next(item for item in catalogs if item["workspace_id"] == workspace["id"])
    assert global_catalog["skill_count"] == 1
    assert scoped["skill_count"] == 2
    assert scoped["enabled_skill_count"] == 2


def test_global_skill_served_by_every_workspace_catalog(client: TestClient) -> None:
    bootstrap_and_login(client)
    first_ws = create_workspace(client, "skills-global-owner")
    second_ws = create_workspace(client, "skills-global-reader")
    first_local = _create(
        client,
        workspace_id=first_ws["id"],
        name="first-local",
        description="First workspace helper.",
        manifest=_manifest("first-local", "First workspace helper."),
        files=[],
    )
    second_local = _create(
        client,
        workspace_id=second_ws["id"],
        name="second-local",
        description="Second workspace helper.",
        manifest=_manifest("second-local", "Second workspace helper."),
        files=[],
    )
    global_skill = _create(
        client,
        workspace_id=first_ws["id"],
        is_global=True,
        name="shared-global",
        description="Shared global helper.",
        manifest=_manifest("shared-global", "Shared global helper."),
        files=[],
    )

    assert global_skill["workspace_id"] == first_ws["id"]
    for local in (first_local, second_local):
        path = _catalog_path(local)
        names = [
            skill["name"] for skill in client.get(f"{path}/index.json").json()["skills"]
        ]
        assert "shared-global" in names
        assert client.get(f"{path}/shared-global/SKILL.md").status_code == 200

    global_names = [
        skill["name"]
        for skill in client.get(f"{_catalog_path(global_skill)}/index.json").json()["skills"]
    ]
    assert global_names == ["shared-global"]


def test_global_skill_name_unique_across_owner_workspaces(client: TestClient) -> None:
    bootstrap_and_login(client)
    first_ws = create_workspace(client, "skills-global-name-a")
    second_ws = create_workspace(client, "skills-global-name-b")
    _create(
        client,
        workspace_id=first_ws["id"],
        is_global=True,
        name="shared-name",
        description="Owned by the first workspace.",
        manifest=_manifest("shared-name", "Owned by the first workspace."),
        files=[],
    )
    duplicate = client.post(
        "/api/admin/skills",
        json=_payload(
            workspace_id=second_ws["id"],
            is_global=True,
            name="shared-name",
            description="Owned by the second workspace.",
            manifest=_manifest("shared-name", "Owned by the second workspace."),
            files=[],
        ),
        params={"expected_revision": _revision(client)},
    )
    assert duplicate.status_code == 400, duplicate.text
    assert "already exists" in duplicate.text


def test_skill_scope_is_fixed_after_creation(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace = create_workspace(client, "skills-scope-change")
    other_workspace = create_workspace(client, "skills-scope-change-other")
    created = _create(
        client,
        workspace_id=workspace["id"],
        name="fixed-skill",
        description="Scope stays fixed.",
        manifest=_manifest("fixed-skill", "Scope stays fixed."),
        files=[],
    )
    path = _catalog_path(created)
    entry = client.get(f"/api/admin/skills/{created['id']}").json()

    made_global = client.put(
        f"/api/admin/skills/{created['id']}",
        json={**entry, "is_global": True},
        params={"expected_revision": _revision(client)},
    )
    assert made_global.status_code == 400, made_global.text
    assert "fixed after creation" in made_global.text

    moved_workspace = client.put(
        f"/api/admin/skills/{created['id']}",
        json={**entry, "workspace_id": other_workspace["id"]},
        params={"expected_revision": _revision(client)},
    )
    assert moved_workspace.status_code == 400, moved_workspace.text

    current = client.get(f"/api/admin/skills/{created['id']}").json()
    assert current["workspace_id"] == workspace["id"]
    assert current["is_global"] is False
    assert current["token_hint"] == created["catalog_token"][-4:]
    assert [
        skill["name"] for skill in client.get(f"{path}/index.json").json()["skills"]
    ] == ["fixed-skill"]


def test_deleting_workspace_cascades_to_its_skills(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace = create_workspace(client, "skills-cascade-ws")
    local = _create(
        client,
        workspace_id=workspace["id"],
        name="cascade-local",
        description="Owned by the deleted workspace.",
        manifest=_manifest("cascade-local", "Owned by the deleted workspace."),
        files=[],
    )
    global_skill = _create(
        client,
        workspace_id=workspace["id"],
        is_global=True,
        name="cascade-global",
        description="Also owned by the deleted workspace.",
        manifest=_manifest("cascade-global", "Also owned by the deleted workspace."),
        files=[],
    )
    paths = [_catalog_path(local), _catalog_path(global_skill)]

    deleted = client.delete(f"/api/admin/workspaces/{workspace['id']}")
    assert deleted.status_code == 204, deleted.text
    assert client.post("/api/admin/skills/reload").status_code == 200

    names = {entry["name"] for entry in client.get("/api/admin/skills").json()["entries"]}
    assert "cascade-local" not in names
    assert "cascade-global" not in names
    for path in paths:
        assert client.get(f"{path}/index.json").status_code == 404


def test_catalog_token_rotation_affects_every_skill_in_scope(client: TestClient) -> None:
    bootstrap_and_login(client)
    first = _create(client, is_global=True)
    second = _create(
        client,
        is_global=True,
        name="docs-review",
        description="Review documentation.",
        manifest=_manifest("docs-review", "Review documentation."),
        files=[],
    )
    old_path = _catalog_path(first)

    rotated = client.post(
        f"/api/admin/skills/{second['id']}/rotate-token",
        params={"expected_revision": _revision(client)},
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["catalog_token"] != first["catalog_token"]
    new_path = _catalog_path(rotated.json())
    assert client.get(f"{old_path}/index.json").status_code == 404
    assert [
        skill["name"] for skill in client.get(f"{new_path}/index.json").json()["skills"]
    ] == ["docs-review", "git-release"]

    listed = client.get("/api/admin/skills").json()
    assert listed["catalogs"][0]["token_hint"] == rotated.json()["catalog_token"][-4:]
    for entry in listed["entries"]:
        assert entry["token_hint"] == rotated.json()["catalog_token"][-4:]


def test_skill_names_must_be_unique_within_a_catalog(client: TestClient) -> None:
    bootstrap_and_login(client)
    _create(client, is_global=True)
    duplicate = client.post(
        "/api/admin/skills",
        json=_payload(is_global=True, name="git-release", files=[]),
        params={"expected_revision": _revision(client)},
    )
    assert duplicate.status_code == 400, duplicate.text
    assert "already exists" in duplicate.text

    workspace = create_workspace(client, "skills-name-ws")
    scoped_duplicate = client.post(
        "/api/admin/skills",
        json=_payload(
            workspace_id=workspace["id"],
            name="git-release",
            description="Another release helper.",
            manifest=_manifest("git-release", "Another release helper."),
            files=[],
        ),
        params={"expected_revision": _revision(client)},
    )
    assert scoped_duplicate.status_code == 400, scoped_duplicate.text


def test_same_skill_name_allowed_in_two_workspaces(client: TestClient) -> None:
    bootstrap_and_login(client)
    first_ws = create_workspace(client, "skills-name-ws-a")
    second_ws = create_workspace(client, "skills-name-ws-b")
    first = _create(
        client,
        workspace_id=first_ws["id"],
        name="ws-only",
        description="Workspace-only skill.",
        manifest=_manifest("ws-only", "Workspace-only skill."),
        files=[],
    )
    second = _create(
        client,
        workspace_id=second_ws["id"],
        name="ws-only",
        description="Workspace-only skill.",
        manifest=_manifest("ws-only", "Workspace-only skill."),
        files=[],
    )
    assert first["catalog_token"] != second["catalog_token"]
    assert client.get(f"{_catalog_path(first)}/ws-only/SKILL.md").status_code == 200
    assert client.get(f"{_catalog_path(second)}/ws-only/SKILL.md").status_code == 200


def test_deleting_a_skill_keeps_the_catalog_until_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    first = _create(client)
    second = _create(
        client,
        name="docs-review",
        description="Review documentation.",
        manifest=_manifest("docs-review", "Review documentation."),
        files=[],
    )
    path = _catalog_path(first)
    deleted = client.delete(
        f"/api/admin/skills/{second['id']}",
        params={"expected_revision": _revision(client)},
    )
    assert deleted.status_code == 204, deleted.text
    assert [skill["name"] for skill in client.get(f"{path}/index.json").json()["skills"]] == [
        "git-release"
    ]

    last = client.delete(
        f"/api/admin/skills/{first['id']}",
        params={"expected_revision": _revision(client)},
    )
    assert last.status_code == 204, last.text
    assert client.get(f"{path}/index.json").status_code == 404


async def test_skill_catalog_notification_reloads_remote_store(client: TestClient) -> None:
    bootstrap_and_login(client)
    assert db_session.session_factory is not None
    observer = SkillCatalogStore()
    await observer.start(db_session.session_factory)
    assert observer.revision == skill_catalog_store.revision

    created = _create(client)
    assert observer.revision < skill_catalog_store.revision
    await reload_on_skill_catalog_notification(observer, skill_catalog_store.revision)
    token = created["catalog_token"]
    assert observer.get_by_token(token) is not None


async def test_skill_catalog_notifier_converges_on_remote_update(client: TestClient) -> None:
    from mcp_gateway.db.session import engine

    bootstrap_and_login(client)
    assert engine is not None
    assert db_session.session_factory is not None
    observer = SkillCatalogStore()
    await observer.start(db_session.session_factory)
    baseline = observer.revision
    event = asyncio.Event()

    async def callback(revision: int) -> None:
        await reload_on_skill_catalog_notification(observer, revision)
        if observer.revision > baseline:
            event.set()

    notifier = ResourceNotifier(
        SKILL_CATALOG_RESOURCE.channel,
        "test-skill-catalog",
        SKILL_CATALOG_RESOURCE.revision_sql,
    )
    notifier.subscribe(callback)
    await notifier.start(engine)
    try:
        created = _create(client)
        await asyncio.wait_for(event.wait(), timeout=10)
        assert observer.revision > baseline
        assert observer.get_by_token(created["catalog_token"]) is not None
    finally:
        await notifier.stop()


async def test_concurrent_skill_catalog_writes_only_one_wins(client: TestClient) -> None:
    bootstrap_and_login(client)
    revision = skill_catalog_store.revision

    async def attempt(name: str) -> object:
        try:
            return await skill_catalog_store.create(
                _payload(
                    name=name,
                    description="Concurrent test skill.",
                    manifest=_manifest(name, "Concurrent test skill."),
                ),
                actor="concurrency-test",
                expected_revision=revision,
            )
        except Exception as exc:  # noqa: BLE001 - inspect concrete conflict below
            return exc

    results = await asyncio.gather(attempt("skill-a"), attempt("skill-b"))
    assert sum(isinstance(result, SkillCatalogRevisionConflict) for result in results) == 1
    assert skill_catalog_store.revision == revision + 1


def test_skill_catalog_audits_all_operations_without_token(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace_id = _workspace_id(client)
    created = _create(client, workspace_id=workspace_id)
    old_token = created["catalog_token"]
    path = _catalog_path(created)
    assert client.get(f"{path}/index.json").status_code == 200
    assert client.get(f"{path}/git-release/SKILL.md").status_code == 200

    entry = client.get(f"/api/admin/skills/{created['id']}").json()
    description = "Prepare a verified release."
    updated = client.put(
        f"/api/admin/skills/{created['id']}",
        json={
            **entry,
            "description": description,
            "manifest": _manifest(description=description),
        },
        params={"expected_revision": _revision(client)},
    )
    assert updated.status_code == 200, updated.text

    rotated = client.post(
        f"/api/admin/skills/{created['id']}/rotate-token",
        params={"expected_revision": updated.json()["revision"]},
    )
    assert rotated.status_code == 200, rotated.text
    new_token = rotated.json()["catalog_token"]
    assert client.get(f"{_catalog_path(rotated.json())}/git-release/SKILL.md").status_code == 200

    assert client.post("/api/admin/skills/reload").status_code == 200
    deleted = client.delete(
        f"/api/admin/skills/{created['id']}",
        params={"expected_revision": rotated.json()["revision"]},
    )
    assert deleted.status_code == 204, deleted.text

    rows = _audit_rows()
    by_operation = {str(row["operation"]): row for row in rows}
    expected_envelopes = {
        "skill_catalog_created": ("skill_catalog_change", "configuration", "create"),
        "skill_catalog_updated": ("skill_catalog_change", "configuration", "update"),
        "skill_catalog_deleted": ("skill_catalog_change", "configuration", "delete"),
        "skill_catalog_token_rotated": (
            "skill_catalog_change",
            "configuration",
            "rotate_token",
        ),
        "skill_catalog_reloaded": ("skill_catalog_change", "configuration", "reload"),
        "skill_catalog_index_served": (
            "skill_catalog_activity",
            "operations",
            "serve_index",
        ),
        "skill_catalog_file_served": (
            "skill_catalog_activity",
            "operations",
            "serve_file",
        ),
    }
    assert expected_envelopes.keys() <= by_operation.keys()
    for operation, envelope in expected_envelopes.items():
        row = by_operation[operation]
        assert (row["dataset"], row["category"], row["action"]) == envelope
        assert row["object_type"] == "skill_catalog"
        if operation == "skill_catalog_reloaded":
            assert row["workspace_id"] is None
        else:
            assert row["workspace_id"] == workspace_id

    assert by_operation["skill_catalog_created"]["object_id"] == str(created["id"])
    assert by_operation["skill_catalog_file_served"]["object_name"] == "git-release"

    for token in (old_token, new_token):
        assert all(token not in str(row["details_json"]) for row in rows)
        assert all(token not in str(row["operation"]) for row in rows)

    created_summary = client.get(
        "/api/admin/audit", params={"operation": "skill_catalog_created"}
    ).json()["items"]
    assert created_summary
    assert "skill catalog" in created_summary[0]["summary"].lower()
    index_summary = client.get(
        "/api/admin/audit", params={"operation": "skill_catalog_index_served"}
    ).json()["items"]
    assert index_summary
    assert "index" in index_summary[0]["summary"].lower()
