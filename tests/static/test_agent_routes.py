"""Source ratchet: agent routers keep no duplicated agent mechanics."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_ROUTERS = (
    _ROOT / "src" / "mcp_gateway" / "api" / "agents.py",
    _ROOT / "src" / "mcp_gateway" / "api" / "user_agents.py",
)
_FORBIDDEN = (
    "select(Agent)",
    "selectinload(",
    "generate_agent_api_key(",
    "hash_token(",
    "key_prefix(",
    "record_audit(",
    "invalidate_grant_cache(",
    "notify_grant_cache_invalidated(",
    "_require_workspace_admin",
    "_check_name_clash",
    "_load_agent_for_user",
)


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_routers_contain_no_duplicated_agent_mechanics() -> None:
    for path in _ROUTERS:
        source = _source(path)
        for token in _FORBIDDEN:
            assert token not in source, f"{path.name} still contains {token!r}"


def test_routers_delegate_to_the_shared_agent_service() -> None:
    for path in _ROUTERS:
        assert "from mcp_gateway.api.agent_service import" in _source(path), path.name


def test_routers_serialize_agents_through_the_subject_mapper() -> None:
    for path in _ROUTERS:
        source = _source(path)
        assert "agent_out_with_subject" in source, path.name
        assert "agent_out(" not in source, f"{path.name} bypasses agent_out_with_subject"
