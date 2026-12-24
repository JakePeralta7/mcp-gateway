"""Release workflow guards.

Mirrors the Ampy3 release shape adapted to the gateway's two CI workflows:
release gates on backend.yml + frontend.yml, publishes the GHCR image with
semver/latest/sha metadata tags plus SBOM and provenance, and creates a
GitHub Release for ``v*`` tags after the image push succeeds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _yaml(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{name} did not parse to a mapping"
    return loaded


def _text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _on(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML implements YAML 1.1, where an unquoted ``on`` key parses as True.
    trigger = workflow.get("on", workflow.get(True))
    assert isinstance(trigger, dict), "workflow has no on: trigger mapping"
    return trigger


def test_release_triggers_on_main_and_version_tags() -> None:
    trigger = _on(_yaml("release.yml"))
    push = trigger["push"]
    assert push["branches"] == ["main"]
    assert push["tags"] == ["v*"]


def test_backend_and_frontend_are_reusable_ci_gates() -> None:
    for name in ("backend.yml", "frontend.yml"):
        assert "workflow_call" in _on(_yaml(name)), name
    release = _yaml("release.yml")
    jobs = release["jobs"]
    assert jobs["backend"]["uses"] == "./.github/workflows/backend.yml"
    assert jobs["frontend"]["uses"] == "./.github/workflows/frontend.yml"
    assert set(jobs["build-and-push"]["needs"]) == {"backend", "frontend"}


def test_release_permissions_and_timeouts() -> None:
    release = _yaml("release.yml")
    assert release["permissions"] == {"contents": "read"}
    build = release["jobs"]["build-and-push"]
    assert build["permissions"] == {"contents": "read", "packages": "write"}
    assert build["timeout-minutes"] == 30
    release_job = release["jobs"]["release"]
    assert release_job["permissions"] == {"contents": "write"}
    assert release_job["timeout-minutes"] == 10


def test_release_checks_versions_and_tag() -> None:
    text = _text("release.yml")
    assert "run: python tools/bump_version.py check" in text
    assert "Verify tag matches project version" in text
    assert 'tag="${GITHUB_REF_NAME#v}"' in text
    assert "pyproject.toml version" in text


def test_release_publishes_ghcr_image_with_metadata_tags_and_attestations() -> None:
    text = _text("release.yml")
    assert "images: ${{ env.REGISTRY }}/${{ steps.owner.outputs.name }}/mcp-gateway" in text
    assert "type=sha,prefix=sha-" in text
    assert "type=raw,value=latest,enable=${{ github.ref == 'refs/heads/main' }}" in text
    assert (
        "type=semver,pattern={{version}},enable=${{ startsWith(github.ref, 'refs/tags/v') }}"
        in text
    )
    assert "submodules: true" in text
    assert "sbom: true" in text
    assert "provenance: mode=max" in text
    assert "cache-from: type=gha" in text
    assert "cache-to: type=gha,mode=max" in text
    assert "file: docker/app.Dockerfile" in text
    assert "push: true" in text


def test_release_job_creates_github_release_after_push_for_tags() -> None:
    release = _yaml("release.yml")
    release_job = release["jobs"]["release"]
    assert release_job["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert release_job["needs"] == "build-and-push"
    text = _text("release.yml")
    assert "uses: softprops/action-gh-release@" in text
    assert "generate_release_notes: true" in text
