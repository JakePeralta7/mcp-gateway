"""Container exposure hardening for the LAN-direct app service (Task 13).

Decision D1 keeps the app port published on all LAN interfaces, so the
hardening lives in the image/compose instead: a non-root runtime user,
read-only rootfs with tmpfs only for /tmp, cap_drop ALL, and
no-new-privileges, with the persistent audit-spool/env/CA volumes as the
only other writable paths. The HTTPS cookie coupling itself is covered in
test_config_validation.py; here we pin the conservative defaults it relies
on (session_cookie_secure=false for LAN HTTP, trusted_proxies empty =
trust nobody).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from app.config import Settings
from app.config_registry import STATIC_DEFAULTS

REPO_ROOT = Path(__file__).resolve().parents[2]


def _runtime_stage() -> str:
    text = (REPO_ROOT / "docker" / "app.Dockerfile").read_text(encoding="utf-8")
    return text.split("AS runtime", 1)[1]


def _app_service() -> dict:
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    return compose["services"]["app"]


def test_compose_build_uses_explicit_dockerfile() -> None:
    assert _app_service()["build"] == {"context": ".", "dockerfile": "docker/app.Dockerfile"}


# -- Dockerfile: non-root runtime user ---------------------------------------


def test_dockerfile_runtime_runs_as_nonroot_gateway_user() -> None:
    runtime = _runtime_stage()
    users = [line.split()[1] for line in runtime.splitlines() if line.startswith("USER ")]
    assert users == ["gateway"]
    # Fixed uid/gid (not --system): operators chown the host env dir and
    # pre-existing volumes to this known owner on upgrade.
    assert "groupadd --gid 10001 gateway" in runtime
    assert re.search(r"useradd\b[^\n]*--uid 10001\b[^\n]*\bgateway\b", runtime)
    # Build steps run as root; the drop to USER happens after the copies.
    assert runtime.index("USER gateway") > runtime.rindex("COPY ")


def test_dockerfile_precreates_writable_dirs_owned_by_gateway() -> None:
    runtime = _runtime_stage()
    for path in ("/var/lib/mcp-gateway/spool", "/var/lib/mcp-gateway/env", "/etc/mcp-gateway"):
        assert path in runtime
    # Spool/env contents are owner-only (0600 files); the CA dir stays
    # traverse-by-others so MCP containers can read the shared bundle.
    assert "chmod 0700 /var/lib/mcp-gateway/spool /var/lib/mcp-gateway/env" in runtime
    assert "chown -R gateway:gateway /var/lib/mcp-gateway /etc/mcp-gateway" in runtime


# -- compose: app-service hardening -------------------------------------------


def test_compose_app_service_is_hardened() -> None:
    app = _app_service()
    assert app["read_only"] is True
    assert app["cap_drop"] == ["ALL"]
    assert any("no-new-privileges" in str(opt) for opt in app["security_opt"])


def _tmpfs_targets(app: dict) -> set[str]:
    targets = set()
    for entry in app.get("tmpfs") or []:
        if isinstance(entry, dict):
            targets.add(str(entry["target"]))
        else:
            targets.add(str(entry).split(":")[0])
    return targets


def test_compose_tmpfs_covers_only_ephemeral_tmp() -> None:
    # Persistent writable paths (spool/env/CA) must stay volumes below,
    # never tmpfs; only /tmp is ephemeral (tempfile fallbacks, spooling).
    assert _tmpfs_targets(_app_service()) == {"/tmp"}


def test_compose_app_port_stays_lan_published_per_d1() -> None:
    # D1: no loopback bind - the published port stays all-interfaces.
    assert _app_service()["ports"] == ["${MCP_GATEWAY_PORT:-8001}:80"]


def test_compose_writable_paths_are_persistent_volumes() -> None:
    volumes = {str(volume) for volume in _app_service()["volumes"]}
    assert "audit_spool:/var/lib/mcp-gateway/spool" in volumes
    assert "ca_bundle:/etc/mcp-gateway" in volumes
    assert "/var/lib/mcp-gateway/env:/var/lib/mcp-gateway/env" in volumes


# -- conservative LAN-HTTP defaults -------------------------------------------


def test_cookie_and_proxy_defaults_stay_conservative() -> None:
    settings = Settings(_env_file=None)
    # LAN HTTP default; the HTTPS coupling is enforced by config validation
    # (test_config_validation.py) and must not be weakened by a new default.
    assert settings.session_cookie_secure is False
    # Empty = trust nobody: X-Forwarded-For ignored for direct clients.
    assert settings.trusted_proxies == ""
    assert STATIC_DEFAULTS["session_cookie_secure"] is False
    assert STATIC_DEFAULTS["trusted_proxies"] == ""


# -- docs snippet parity --------------------------------------------------------


def test_operations_app2_snippet_carries_app_hardening() -> None:
    # The multi-replica docs snippet must not silently produce an
    # unhardened second replica: parse its YAML block and pin the app-2
    # hardening keys (and liveness healthcheck) to the shipped app service.
    doc_path = REPO_ROOT / "docs" / "content" / "operations" / "index.md"
    doc = doc_path.read_text(encoding="utf-8")
    start = doc.index("  app-2:")
    fence_open = doc.rindex("```yaml", 0, start) + len("```yaml")
    snippet = doc[fence_open : doc.index("```", start)]
    app2 = yaml.safe_load(snippet)["services"]["app-2"]
    assert app2["read_only"] is True
    assert _tmpfs_targets(app2) == {"/tmp"}
    assert app2["cap_drop"] == ["ALL"]
    assert any("no-new-privileges" in str(opt) for opt in app2["security_opt"])
    healthcheck = " ".join(str(part) for part in app2["healthcheck"]["test"])
    assert "http://127.0.0.1:80/healthz" in healthcheck
