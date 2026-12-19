"""Git skill sources: URL/ref policy, discovery, planner, backoff (no services)."""

from __future__ import annotations

import json

import pytest
from dulwich.objects import Blob, Commit, Tree
from dulwich.repo import Repo

from mcp_gateway.api.schemas.skill_sources import source_out
from mcp_gateway.db.models import SkillSource
from mcp_gateway.skills.git_source import (
    SkillSourceError,
    SourceLimits,
    _classify,
    discover_skills,
    fetch_snapshot,
    resolve_remote_ref,
    sanitize_repo_url,
    validate_ref,
    validate_repo_url,
    validate_subdir,
)
from mcp_gateway.skills.source_store import credential_hint
from mcp_gateway.skills.source_sync import backoff_seconds, plan_snapshot, sync_delay

MANIFEST = "---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n"


def _manual_repo(tmp_path, files: dict[tuple[str, ...], tuple[int, bytes]]) -> tuple[Repo, Commit]:
    """Build a repo with exact tree modes (symlink/gitlink) and no OS support needed."""
    base = tmp_path / "manual"
    base.mkdir(parents=True, exist_ok=True)
    repo = Repo.init(str(base))

    def build(node: dict) -> bytes:
        tree = Tree()
        for name, value in node.items():
            if isinstance(value, tuple):
                mode, content = value
                if mode == 0o160000:
                    sha = content
                else:
                    blob = Blob.from_string(content)
                    repo.object_store.add_object(blob)
                    sha = blob.id
                tree.add(name.encode(), mode, sha)
            else:
                tree.add(name.encode(), 0o040000, build(value))
        repo.object_store.add_object(tree)
        return tree.id

    root: dict = {}
    for path, value in files.items():
        node = root
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = value
    commit = Commit()
    commit.tree = build(root)
    commit.author = commit.committer = b"Test <test@example.com>"
    commit.commit_time = commit.author_time = 0
    commit.commit_timezone = commit.author_timezone = 0
    commit.message = b"fixture"
    repo.object_store.add_object(commit)
    repo.refs[b"refs/heads/main"] = commit.id
    return repo, commit


def _skill(name: str, description: str = "A test skill.") -> bytes:
    return MANIFEST.format(name=name, description=description).encode()


def test_repo_url_policy():
    assert (
        validate_repo_url("https://GitHub.com/o/r.git", ["github.com"])
        == "https://github.com/o/r.git"
    )
    assert validate_repo_url("https://git.example.com/o/r", ["*.example.com"])
    with pytest.raises(SkillSourceError, match="https"):
        validate_repo_url("http://github.com/o/r", ["github.com"])
    with pytest.raises(SkillSourceError, match="credentials"):
        validate_repo_url("https://user:token@github.com/o/r", ["github.com"])
    with pytest.raises(SkillSourceError, match="query"):
        validate_repo_url("https://github.com/o/r?token=x", ["github.com"])
    with pytest.raises(SkillSourceError, match="allowlist"):
        validate_repo_url("https://evil.example/o/r", ["github.com"])
    with pytest.raises(SkillSourceError, match="not allowed"):
        validate_repo_url("https://127.0.0.1/o/r", ["127.0.0.1"])
    with pytest.raises(SkillSourceError, match="not allowed"):
        validate_repo_url("https://localhost/o/r", ["localhost"])
    assert sanitize_repo_url("https://u:p@h.example:8443/x?q=1#f") == "https://h.example:8443/x"


def test_ref_and_subdir_policy():
    assert validate_ref("main") == "main"
    assert validate_ref("v1.2.3") == "v1.2.3"
    assert validate_ref("a" * 40) == "a" * 40
    for bad in ("", "-x", "a..b", "a b", "refs/heads/x.lock", "x~1", "x^", "x:y"):
        with pytest.raises(SkillSourceError):
            validate_ref(bad)
    assert validate_subdir("/skills/") == "skills"
    assert validate_subdir("") == ""
    for bad in ("../x", "a/../b", "/a//b"):
        with pytest.raises(SkillSourceError):
            validate_subdir(bad)


def test_discovery_finds_nested_and_root_skills(tmp_path):
    repo, commit = _manual_repo(
        tmp_path,
        {
            ("SKILL.md",): (0o100644, _skill("root-skill")),
            ("skills", "alpha", "SKILL.md"): (0o100644, _skill("alpha")),
            ("skills", "alpha", "references", "x.md"): (0o100644, b"ref\n"),
            ("skills", "beta", "SKILL.md"): (0o100644, _skill("beta")),
            ("README.md",): (0o100644, b"not a skill\n"),
            (".hidden", "SKILL.md"): (0o100644, _skill("hidden")),
        },
    )
    found = discover_skills(repo, commit, workspace_id=7, is_global=True)
    by_name = {item.validated.name: item for item in found}
    assert set(by_name) == {"root-skill", "alpha", "beta"}
    assert by_name["alpha"].path == "skills/alpha"
    assert [file.path for file in by_name["alpha"].validated.files] == [
        "SKILL.md",
        "references/x.md",
    ]
    assert by_name["alpha"].validated.workspace_id == 7
    assert by_name["alpha"].validated.is_global is True


def test_discovery_subdir_limits_and_traversal(tmp_path):
    repo, commit = _manual_repo(
        tmp_path,
        {
            ("skills", "alpha", "SKILL.md"): (0o100644, _skill("alpha")),
            ("skills", "deep", "a", "b", "SKILL.md"): (0o100644, _skill("deep")),
        },
    )
    found = discover_skills(repo, commit, subdir="skills", workspace_id=1, is_global=False)
    assert [item.validated.name for item in found] == ["alpha", "deep"]
    with pytest.raises(SkillSourceError, match="maximum depth"):
        discover_skills(
            repo,
            commit,
            subdir="skills",
            workspace_id=1,
            is_global=False,
            limits=SourceLimits(max_depth=2),
        )
    with pytest.raises(SkillSourceError, match="not found"):
        discover_skills(repo, commit, subdir="missing", workspace_id=1, is_global=False)


def test_discovery_rejects_symlink_gitlink_lfs_and_oversize(tmp_path):
    repo, commit = _manual_repo(tmp_path, {("skills", "a", "SKILL.md"): (0o100644, _skill("a"))})
    symlink_repo, symlink_commit = _manual_repo(
        tmp_path / "symlink",
        {
            ("SKILL.md",): (0o100644, _skill("a")),
            ("link",): (0o120000, b"target"),
        },
    )
    with pytest.raises(SkillSourceError, match="symlink"):
        discover_skills(symlink_repo, symlink_commit, workspace_id=1, is_global=False)

    gitlink_repo, gitlink_commit = _manual_repo(
        tmp_path / "gitlink",
        {
            ("SKILL.md",): (0o100644, _skill("a")),
            ("sub",): (0o160000, b"0" * 40),
        },
    )
    with pytest.raises(SkillSourceError, match="submodule"):
        discover_skills(gitlink_repo, gitlink_commit, workspace_id=1, is_global=False)

    lfs_repo, lfs_commit = _manual_repo(
        tmp_path / "lfs",
        {
            ("SKILL.md",): (0o100644, _skill("a")),
            ("big.bin",): (
                0o100644,
                b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n",
            ),
        },
    )
    with pytest.raises(SkillSourceError, match="LFS"):
        discover_skills(lfs_repo, lfs_commit, workspace_id=1, is_global=False)

    with pytest.raises(SkillSourceError, match="maximum size"):
        discover_skills(
            repo,
            commit,
            workspace_id=1,
            is_global=False,
            limits=SourceLimits(max_repo_bytes=10),
        )


def test_discovery_rejects_duplicate_names_and_bad_manifest(tmp_path):
    repo, commit = _manual_repo(
        tmp_path,
        {
            ("a", "SKILL.md"): (0o100644, _skill("same")),
            ("b", "SKILL.md"): (0o100644, _skill("same")),
        },
    )
    with pytest.raises(SkillSourceError, match="duplicate"):
        discover_skills(repo, commit, workspace_id=1, is_global=False)

    bad_repo, bad_commit = _manual_repo(
        tmp_path / "bad", {("SKILL.md",): (0o100644, b"# no frontmatter\n")}
    )
    with pytest.raises(SkillSourceError, match="frontmatter"):
        discover_skills(bad_repo, bad_commit, workspace_id=1, is_global=False)


def test_fetch_snapshot_from_local_repo_and_pin(tmp_path):
    from dulwich import porcelain

    work = tmp_path / "work"
    work.mkdir()
    repo = Repo.init(str(work))
    (work / "skills" / "alpha").mkdir(parents=True)
    (work / "skills" / "alpha" / "SKILL.md").write_bytes(_skill("alpha"))
    porcelain.add(repo, "skills")
    sha = porcelain.commit(repo, b"test", author=b"A <a@b.c>", committer=b"A <a@b.c>").decode()
    branch = porcelain.active_branch(repo).decode()
    repo.close()

    assert resolve_remote_ref(str(work), branch) == sha
    snapshot = fetch_snapshot(str(work), branch, workspace_id=1, is_global=False, subdir="skills")
    assert snapshot.commit == sha
    assert [item.validated.name for item in snapshot.skills] == ["alpha"]
    pinned = fetch_snapshot(str(work), sha, workspace_id=1, is_global=False, commit=sha)
    assert pinned.commit == sha
    with pytest.raises(SkillSourceError, match="not found"):
        resolve_remote_ref(str(work), "missing-branch")


def test_planner_and_backoff():
    assert plan_snapshot({"a": "1", "b": "2", "gone": "1"}, {"a": "1", "b": "3", "new": "1"}) == {
        "added": ["new"],
        "updated": ["b"],
        "removed": ["gone"],
    }
    assert backoff_seconds(300, 0) == 300
    assert backoff_seconds(300, 1) == 600
    assert backoff_seconds(300, 99) == 6 * 60 * 60
    assert sync_delay(300, failure_count=0, jitter_fraction=0) == 300
    assert sync_delay(300, failure_count=1, jitter_fraction=0) == 600
    # Jitter is clamped to 25% so a caller cannot inflate the interval.
    assert sync_delay(300, jitter_fraction=1.0) == 375
    assert sync_delay(300, jitter_fraction=0.1) == 330


def test_errors_and_responses_never_carry_the_token():
    token = "ghp_supersecrettoken"
    error = _classify(
        Exception(f"failed to fetch https://x-access-token:{token}@github.com/o/r 401"),
        token,
    )
    assert error.category == "auth_failed"
    assert token not in error.message
    assert token not in str(error)
    assert "github.com" not in error.message

    hint = credential_hint(token)
    assert token not in hint
    row = SkillSource(
        id=3,
        workspace_id=1,
        is_global=False,
        label="hub",
        repo_url="https://github.com/o/r.git",
        ref="main",
        source_mode="track",
        subdir="",
        credential_ct="ciphertext-blob",
        credential_hint=hint,
        schedule_seconds=3600,
        auto_apply=False,
        enabled=True,
        last_status="never",
        failure_count=0,
    )
    payload = json.dumps(source_out(row).model_dump())
    assert "ciphertext-blob" not in payload
    assert token not in payload
    assert hint in payload


def test_source_router_precedes_catalog_entry_routes():
    """``/sources`` must not be swallowed by ``/api/admin/skills/{entry_id}``."""
    from mcp_gateway.composition import features

    names = [feature.name for feature in features()]
    assert names.index("skill_sources") < names.index("skill_catalog_admin")


def test_source_schemas_never_expose_the_credential():
    from mcp_gateway.api.schemas.skill_sources import SkillSourceIn, SkillSourceOut

    assert "credential" not in SkillSourceOut.model_fields
    assert "credential_ct" not in SkillSourceOut.model_fields
    payload = SkillSourceIn(
        workspace_id=1,
        label="hub",
        repo_url="https://github.com/o/r.git",
        credential="super-secret",
    )
    assert "super-secret" not in repr(payload)


def test_fetch_never_runs_repository_hooks(tmp_path):
    """Blob-only fetch: a hostile post-checkout hook must not execute."""
    from dulwich import porcelain

    work = tmp_path / "hooked"
    work.mkdir()
    repo = Repo.init(str(work))
    (work / "SKILL.md").write_bytes(_skill("hooked"))
    porcelain.add(repo, "SKILL.md")
    porcelain.commit(repo, b"test", author=b"A <a@b.c>", committer=b"A <a@b.c>")
    branch = porcelain.active_branch(repo).decode()
    repo.close()

    sentinel = tmp_path / "hook-ran"
    hook = work / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\\ntouch '{sentinel.as_posix()}'\\n", encoding="utf-8")

    fetch_snapshot(str(work), branch, workspace_id=1, is_global=False)
    assert not sentinel.exists()


def test_credential_hint_fits_model_and_migration_column():
    """A 40-char PAT hint (hint_for max is 64) must fit the varchar column."""
    import re
    from pathlib import Path

    from mcp_gateway.db.models import SkillSource
    from mcp_gateway.skills.source_store import encrypt_credential

    column_length = SkillSource.__table__.c.credential_hint.type.length
    assert column_length is not None and column_length >= 64
    for token in ("ghp_" + "a" * 36, "x" * 100):
        _ciphertext, hint = encrypt_credential(token, b"k" * 32)
        assert len(hint) <= column_length
        assert token not in hint

    migration = (
        Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0008_skill_sources.py"
    ).read_text(encoding="utf-8")
    match = re.search(r'sa\.Column\(\s*"credential_hint",\s*sa\.String\(length=(\d+)\)', migration)
    assert match is not None
    assert int(match.group(1)) == column_length


def test_fetch_guard_bounds_bytes_hosts_and_deadline():
    import time

    from mcp_gateway.skills.git_source import FetchGuard, _git_config

    guard = FetchGuard(max_bytes=5, timeout_seconds=60, allowed_hosts=("github.com",))
    guard.check_url("https://github.com/o/r")
    with pytest.raises(SkillSourceError, match="not allowed"):
        guard.check_url("https://evil.example/o/r")
    with pytest.raises(SkillSourceError, match="not allowed"):
        guard.check_url("http://github.com/o/r")
    guard.consume(5)
    with pytest.raises(SkillSourceError, match="maximum size"):
        guard.consume(1)

    expired = FetchGuard(max_bytes=5, timeout_seconds=60, started=time.monotonic() - 61)
    with pytest.raises(SkillSourceError, match="timed out"):
        expired.check_deadline()

    config = _git_config(123)
    assert config.get((b"http",), b"timeout") == b"123"


def test_guarded_pool_manager_aborts_oversize_and_cross_host_redirect():
    from mcp_gateway.skills.git_source import FetchGuard, _GuardedPoolManager

    class _Response:
        def __init__(self, chunks, final_url):
            self._chunks = list(chunks)
            self._final_url = final_url

        def read(self, amt=None):
            return self._chunks.pop(0) if self._chunks else b""

        def geturl(self):
            return self._final_url

    class _Manager:
        def __init__(self, response):
            self.response = response
            self.requested = []

        def request(self, method, url, **kwargs):
            self.requested.append(url)
            return self.response

    guard = FetchGuard(max_bytes=5, timeout_seconds=60, allowed_hosts=("github.com",))
    manager = _Manager(_Response([b"abc", b"def"], "https://github.com/o/r"))
    bounded = _GuardedPoolManager(manager, guard)
    response = bounded.request("GET", "https://github.com/o/r")
    assert response.read() == b"abc"
    with pytest.raises(SkillSourceError, match="maximum size"):
        response.read()

    redirecting = _GuardedPoolManager(
        _Manager(_Response([], "https://evil.example/steal")),
        FetchGuard(max_bytes=5, timeout_seconds=60, allowed_hosts=("github.com",)),
    )
    with pytest.raises(SkillSourceError, match="not allowed"):
        redirecting.request("GET", "https://github.com/o/r")

    blocked = _GuardedPoolManager(
        _Manager(_Response([], "https://github.com/o/r")),
        FetchGuard(max_bytes=5, timeout_seconds=60, allowed_hosts=("github.com",)),
    )
    with pytest.raises(SkillSourceError, match="not allowed"):
        blocked.request("GET", "https://evil.example/o/r")


def test_pin_mode_requires_a_commit_sha():
    from mcp_gateway.skills.source_store import validate_source_mode

    validate_source_mode("a" * 40, "pin")
    validate_source_mode("main", "track")
    with pytest.raises(ValueError, match="40-character"):
        validate_source_mode("main", "pin")
