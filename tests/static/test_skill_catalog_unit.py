"""Skill catalog file/size limit checks (no DB/Docker needed)."""

from __future__ import annotations

import pytest

from mcp_gateway.skills.catalog import SkillCatalogError, validate_and_build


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


def test_skill_catalog_enforces_file_and_size_limits() -> None:
    files = [{"path": f"docs/file-{index}.md", "content": "x"} for index in range(512)]
    with pytest.raises(SkillCatalogError, match="at most 512 files"):
        validate_and_build(_payload(files=files))

    huge = _payload(files=[{"path": "docs/huge.md", "content": "x" * (16 * 1024 * 1024)}])
    with pytest.raises(SkillCatalogError, match="byte limit"):
        validate_and_build(huge)
