"""Add the database-backed configuration store

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-19 13:00:00.000000

``app_config`` holds typed non-secret values, ``app_secrets`` holds
envelope-encrypted secrets, and ``config_state`` is the singleton global
revision used for optimistic concurrency and change notifications. Existing
legacy ``app_settings`` rows and ``GATEWAY_*`` environment values are imported
once so upgrades keep customised values. Deployments that already have admins
are marked as having completed first-run setup.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LEGACY_INT_KEYS = (
    "rbac_cache_ttl",
    "db_retry_max_attempts",
    "db_retry_base_delay_ms",
    "db_retry_max_delay_ms",
)

# Every non-bootstrap key accepted by the pre-DB ``GATEWAY_*`` settings class.
# The DSN is excluded: it belongs in bootstrap.toml, not app_config.
_LEGACY_ENV_PREFIX = "GATEWAY_"
_LEGACY_ENV_TYPES: dict[str, str] = {
    "app_name": "str",
    "host": "str",
    "port": "int",
    "log_level": "str",
    "clickhouse_url": "str",
    "clickhouse_database": "str",
    "audit_spool_dir": "str",
    "session_cookie_name": "str",
    "session_cookie_secure": "bool",
    "session_ttl_hours": "int",
    "agent_key_prefix": "str",
    "approval_secret": "secret",
    "trusted_proxies": "str",
    "webhook_secret": "secret",
    "agent_auth_mode": "str",
    "oidc_issuer_url": "str",
    "oidc_audience": "str",
    "oidc_role_claim": "str",
    "oidc_jwks_cache_ttl": "int",
    "oidc_ssl_verify": "bool",
    "oidc_client_id": "str",
    "oidc_client_secret": "secret",
    "oidc_redirect_uri": "str",
    "tool_cache_ttl_seconds": "int",
    "tool_cache_max_entries": "int",
    "tool_exposure_mode": "str",
    "tool_search_strategy": "str",
    "tool_search_max_results": "int",
    "tool_search_min_tools": "int",
    "tool_search_always_visible": "str",
    "tool_search_result_format": "str",
    "mcp_heartbeat_interval_seconds": "float",
    "mcp_heartbeat_timeout_seconds": "float",
    "hitl_timeout_seconds": "float",
    "otel_exporter_otlp_endpoint": "str",
    "otel_exporter_otlp_protocol": "str",
    "environment": "str",
    "max_request_size_mb": "int",
    "allowed_origins": "list",
    "allowed_hosts": "list",
    "docker_socket": "str",
    "docker_default_pull_policy": "str",
    "docker_default_network": "str",
    "compose_project": "str",
    "container_runtime": "str",
    "mcp_http_address_mode": "str",
    "mcp_env_delivery": "str",
    "mcp_gateway_network": "str",
    "mcp_http_connect_timeout_seconds": "float",
    "mcp_http_probe_interval_seconds": "float",
    "mcp_http_request_timeout_seconds": "float",
    "mcp_http_sse_read_timeout_seconds": "float",
    "ca_bundle_path": "str",
    "ca_bundle_volume": "str",
    "mcp_memory_limit_mb": "int",
    "mcp_cpus_limit": "float",
    "mcp_pids_limit": "int",
    "frontend_mode": "str",
    "vite_dev_url": "str",
    "web_dist_dir": "str",
    "public_base_url": "str",
}
_TRUE_VALUES = {"true", "1", "yes", "on"}
_FALSE_VALUES = {"false", "0", "no", "off"}


def _legacy_env_rows() -> tuple[dict[str, Any], dict[str, str]]:
    """Coerce legacy ``GATEWAY_*`` env vars into typed DB values and secrets."""
    values: dict[str, Any] = {}
    secrets: dict[str, str] = {}
    for name, raw in os.environ.items():
        if not name.startswith(_LEGACY_ENV_PREFIX):
            continue
        key = name[len(_LEGACY_ENV_PREFIX) :].lower()
        kind = _LEGACY_ENV_TYPES.get(key)
        if kind is None or not raw:
            continue  # unknown key (e.g. GATEWAY_TEST_*) or unset value
        try:
            if kind == "secret":
                secrets[key] = raw
            elif kind == "int":
                values[key] = int(raw)
            elif kind == "float":
                parsed = float(raw)
                if not math.isfinite(parsed):
                    raise ValueError(f"{name} must be a finite number")
                values[key] = parsed
            elif kind == "bool":
                lowered = raw.strip().lower()
                if lowered in _TRUE_VALUES:
                    values[key] = True
                elif lowered in _FALSE_VALUES:
                    values[key] = False
                else:
                    raise ValueError(f"{name} must be a boolean")
            elif kind == "list":
                values[key] = [part.strip() for part in raw.split(",") if part.strip()]
            else:
                values[key] = raw
        except (TypeError, ValueError) as exc:
            print(f"skipping invalid legacy {name} during config migration: {exc}")
    return values, secrets


def upgrade() -> None:
    op.create_table(
        "app_config",
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("value", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "app_secrets",
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("hint", sa.String(length=64), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "config_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    # Carry over customised legacy runtime settings. The ConfigStore seeds all
    # remaining registry keys on first boot, so only these rows need copying.
    conn = op.get_bind()
    migrated = 0
    insert_config = sa.text(
        "INSERT INTO app_config (key, value, revision, updated_by) "
        "VALUES (:key, :value, 1, 'migration') "
        "ON CONFLICT (key) DO NOTHING"
    )
    for key in _LEGACY_INT_KEYS:
        row = conn.execute(
            sa.text("SELECT value FROM app_settings WHERE key = :key"), {"key": key}
        ).scalar_one_or_none()
        if row is None:
            continue
        try:
            value = int(row)
        except (TypeError, ValueError):
            continue
        conn.execute(insert_config, {"key": key, "value": json.dumps(value)})
        migrated += 1

    # Import the old GATEWAY_* environment contract once. Existing DB rows win;
    # after this migration the database, not the environment, is authoritative.
    legacy_values, legacy_secrets = _legacy_env_rows()
    for key, value in legacy_values.items():
        conn.execute(insert_config, {"key": key, "value": json.dumps(value)})
        migrated += 1
    if legacy_secrets:
        # Secrets need the same master key the application uses; the bootstrap
        # file is the only source for it.
        from mcp_gateway.bootstrap import bootstrap_path
        from mcp_gateway.secrets import encrypt, hint_for, load_master_key

        master_key = load_master_key(bootstrap_path())
        for key, raw in legacy_secrets.items():
            conn.execute(
                sa.text(
                    "INSERT INTO app_secrets (key, ciphertext, hint, revision, updated_by) "
                    "VALUES (:key, :ciphertext, :hint, 1, 'migration') "
                    "ON CONFLICT (key) DO NOTHING"
                ),
                {
                    "key": key,
                    "ciphertext": encrypt(raw, master_key),
                    "hint": hint_for(raw),
                },
            )
            migrated += 1

    # An upgraded deployment already has administrators: skip the first-run
    # wizard instead of forcing a second bootstrap.
    if conn.execute(sa.text("SELECT count(*) FROM admin_users")).scalar_one():
        conn.execute(
            insert_config, {"key": "setup_completed", "value": json.dumps(True)}
        )
        migrated += 1

    conn.execute(
        sa.text(
            "INSERT INTO config_state (id, revision) VALUES (1, 1) "
            "ON CONFLICT (id) DO NOTHING"
        )
    )
    if migrated:
        print(f"migrated {migrated} legacy setting(s) into the config store")


def downgrade() -> None:
    op.drop_table("config_state")
    op.drop_table("app_secrets")
    op.drop_table("app_config")
