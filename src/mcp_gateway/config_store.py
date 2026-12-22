"""Database-backed application configuration store.

``app_config`` / ``app_secrets`` are the runtime source of truth. This module:

* seeds a fresh database from the boot contract's values,
* keeps an in-memory snapshot for synchronous reads by request handlers,
* overlays values onto the legacy ``settings`` object so existing consumers see
  database values without a big-bang rewrite,
* validates every write and guards it with a global optimistic-concurrency
  revision, and
* broadcasts changes over Postgres ``NOTIFY`` so other replicas reload.

Secrets are decrypted once into the in-memory snapshot at load time. They are
never returned by a read API and never written in plaintext.
"""

from __future__ import annotations

import logging
import os
import secrets as pysecrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway import secrets as secret_crypto
from mcp_gateway.config import settings, validate_config_snapshot
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.config_registry import CONFIG_SPECS, SECRET_KEYS, ConfigSpec
from mcp_gateway.db.models import AppConfig, AppSecret, ConfigState, Mcp
from mcp_gateway.db.revisioned import (
    CONFIG_RESOURCE,
    STATE_ID,
    LoopBoundLock,
    bump_revision,
    load_revisioned_snapshot,
    lock_revision,
    reload_on_revision_notification,
)

logger = logging.getLogger(__name__)

_LEGACY_ENV_PREFIX = "GATEWAY_"


def legacy_env_seed_values(
    master_key: bytes,
) -> tuple[dict[str, Any], dict[str, tuple[str, str]]]:
    """Read pre-DB ``GATEWAY_*`` values for the one-time seed/migration path.

    This is deliberately called only from :meth:`ConfigStore._seed_if_empty`.
    It writes into Postgres once and never acts as a runtime config source:
    after seeding, the database rows are authoritative even if the old
    environment variables remain set. ``GATEWAY_DATABASE_URL`` is excluded
    because the DSN belongs to the bootstrap env ``MCP_GATEWAY_DATABASE_URL``.
    """
    values: dict[str, Any] = {}
    encrypted: dict[str, tuple[str, str]] = {}
    for name, raw in os.environ.items():
        if not name.startswith(_LEGACY_ENV_PREFIX):
            continue
        key = name[len(_LEGACY_ENV_PREFIX) :].lower()
        if key == "database_url":
            continue
        spec = CONFIG_SPECS.get(key)
        if spec is None or not raw:
            continue  # unknown key (e.g. GATEWAY_TEST_*) or empty: nothing to import
        if spec.secret:
            encrypted[key] = (
                secret_crypto.encrypt(raw, master_key),
                secret_crypto.hint_for(raw),
            )
            continue
        try:
            values[key] = spec.validate(raw)
        except TypeError, ValueError:
            logger.warning("Ignoring invalid legacy %s value during config seed", name)
    return values, encrypted


class ConfigError(RuntimeError):
    """Raised for invalid config writes or revision conflicts."""


class ConfigRevisionConflict(ConfigError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"config revision conflict: expected {expected}, current {actual}")
        self.expected = expected
        self.actual = actual


def _missing_config() -> Exception:
    return ConfigError("config has not been initialised")


def _config_conflict(expected: int, actual: int) -> Exception:
    return ConfigRevisionConflict(expected, actual)


@dataclass(frozen=True)
class SettingsAssignment:
    """One planned write from a config reload onto a settings-like target."""

    key: str
    value: Any
    applied_value: Any
    secret: bool


class ConfigStore:
    def __init__(self, master_key: bytes) -> None:
        self._master_key = master_key
        self._values: dict[str, Any] = {}
        self._secret_values: dict[str, str] = {}
        # Values actually applied to the process singleton. Restart-required
        # keys stay here until the next process start so a hot reload cannot
        # change behaviour that was snapshotted by middleware/clients.
        self._applied_values: dict[str, Any] = {}
        self._applied_secrets: dict[str, str] = {}
        self._revision = 0
        self._loaded = False
        # Serialises concurrent reloads so a slow reader cannot overwrite a
        # newer snapshot applied by another NOTIFY/writer. The lock is bound to
        # its event loop; tests (and asyncio.run preloads) use several loops.
        self._reload_lock = LoopBoundLock()
        self._factory: async_sessionmaker[AsyncSession] | None = None
        # Published atomically after each applied reload; readers keep the
        # instance they captured, so a concurrent reload cannot mix revisions.
        self._published_snapshot = RuntimeSnapshot(revision=0, loaded=False)

    # -- process-wide singleton -------------------------------------------
    _instance: ConfigStore | None = None

    @classmethod
    def configure(cls, master_key: bytes) -> ConfigStore:
        cls._instance = cls(master_key)
        return cls._instance

    @classmethod
    def instance(cls) -> ConfigStore:
        if cls._instance is None:
            raise RuntimeError("ConfigStore has not been configured")
        return cls._instance

    # -- snapshot reads ----------------------------------------------------
    @property
    def master_key(self) -> bytes:
        """Bootstrap master key sealing ``app_secrets`` and MCP env secrets."""
        return self._master_key

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def loaded(self) -> bool:
        return self._loaded

    def get(self, key: str, default: Any = None) -> Any:
        """Synchronous read of a non-secret config value."""
        if key in self._values:
            return self._values[key]
        spec = CONFIG_SPECS.get(key)
        return spec.default if spec else default

    def get_secret(self, key: str) -> str | None:
        """Synchronous read of a decrypted secret (never log/return this)."""
        return self._secret_values.get(key)

    def get_effective(self, key: str, default: Any = None) -> Any:
        """Read the value currently applied to this process (not the desired DB value)."""
        if key in self._applied_values:
            return self._applied_values[key]
        return self.get(key, default)

    def get_effective_secret(self, key: str) -> str | None:
        return self._applied_secrets.get(key)

    def validate_current(self) -> None:
        """Validate the desired DB snapshot with the shared cross-field rules."""
        candidate = {key: spec.default for key, spec in CONFIG_SPECS.items() if not spec.secret}
        candidate.update(self._values)
        try:
            validate_config_snapshot(candidate)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    @staticmethod
    def _comparable(key: str, value: Any) -> Any:
        """Normalise optional values before comparing desired/applied state.

        Optional keys are stored as ``""`` but handed to legacy consumers as
        ``None``. Both representations mean "unset" and must not look like a
        pending restart on a fresh database.
        """
        spec = CONFIG_SPECS.get(key)
        if spec is not None and spec.optional and value in ("", None):
            return ""
        return value

    def pending_restart(self, key: str) -> bool:
        """Whether ``key`` has a desired value the running process lacks."""
        spec = CONFIG_SPECS.get(key)
        if spec is None or not spec.restart_required:
            return False
        if spec.secret:
            return self._secret_values.get(key, "") != self._applied_secrets.get(key, "")
        return self._comparable(key, self.get(key, spec.default)) != self._comparable(
            key, self.get_effective(key, spec.default)
        )

    def pending_restart_keys(self) -> list[str]:
        """Keys whose desired DB value differs from the running process value."""
        return [key for key in CONFIG_SPECS if self.pending_restart(key)]

    def snapshot(self, *, include_secrets: bool = False) -> dict[str, Any]:
        result = dict(self._values)
        if include_secrets:
            result.update(self._secret_values)
        return result

    def runtime_snapshot(self) -> RuntimeSnapshot:
        """Return the latest published immutable view.

        This is one atomic attribute read, so it is safe from the threadpool
        FastAPI uses for sync dependencies while a reload runs in the event
        loop. Capture it once per request and read every setting from it.
        """
        return self._published_snapshot

    def _publish_snapshot(self) -> RuntimeSnapshot:
        snapshot = RuntimeSnapshot(
            revision=self._revision,
            loaded=self._loaded,
            values=self._values,
            secrets=self._secret_values,
            applied_values=self._applied_values,
            applied_secrets=self._applied_secrets,
        )
        self._published_snapshot = snapshot
        return snapshot

    # -- loading -----------------------------------------------------------
    async def start(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Seed (if needed) and load the whole config into memory."""
        self._factory = factory
        await self._seed_if_empty(factory)
        await self.reload(factory, initial=True)

    async def reload(
        self,
        factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        initial: bool = False,
    ) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("ConfigStore has no session factory")
        async with self._reload_lock.for_current_loop():

            async def _load_snapshot(
                db: AsyncSession,
            ) -> tuple[dict[str, Any], dict[str, str], list[str], list[str]]:
                values: dict[str, Any] = {}
                secret_values: dict[str, str] = {}
                decrypt_failed: list[str] = []
                validation_errors: list[str] = []
                rows = (await db.execute(select(AppConfig))).scalars().all()
                for row in rows:
                    spec = CONFIG_SPECS.get(row.key)
                    if spec is None or spec.secret:
                        continue
                    try:
                        values[row.key] = spec.validate(row.value)
                    except (ValueError, TypeError) as exc:
                        validation_errors.append(f"{row.key}: {exc}")
                secret_rows = (await db.execute(select(AppSecret))).scalars().all()
                for secret_row in secret_rows:
                    if secret_row.key not in SECRET_KEYS:
                        continue
                    try:
                        secret_values[secret_row.key] = secret_crypto.decrypt(
                            secret_row.ciphertext, self._master_key
                        )
                    except secret_crypto.SecretsError:
                        decrypt_failed.append(secret_row.key)
                        logger.error(
                            "Cannot decrypt stored secret %s (master key changed?)",
                            secret_row.key,
                        )
                return values, secret_values, decrypt_failed, validation_errors

            # A revision is only meaningful when it describes the rows just
            # read; the shared helper re-reads until before/after match (see
            # ``db.revisioned.load_revisioned_snapshot``).
            (
                (values, secret_values, decrypt_failed, validation_errors),
                revision,
            ) = await load_revisioned_snapshot(
                factory,
                CONFIG_RESOURCE,
                _load_snapshot,
                changed_error=lambda: ConfigError("config changed repeatedly while reloading"),
                label="Config",
                log=logger,
            )

            if decrypt_failed:
                raise ConfigError("cannot decrypt stored secret(s): " + ", ".join(decrypt_failed))

            if validation_errors:
                raise ConfigError("invalid stored config value(s): " + "; ".join(validation_errors))

            candidate = {key: spec.default for key, spec in CONFIG_SPECS.items() if not spec.secret}
            candidate.update(values)
            try:
                validate_config_snapshot(candidate)
            except ValueError as exc:
                raise ConfigError(f"stored config is invalid: {exc}") from exc

            self._values = values
            self._secret_values = secret_values
            self._revision = revision
            self._loaded = True
            self._apply_to_settings(initial=initial)

    def _iter_settings_overlay(
        self, *, initial: bool, target: Any = None
    ) -> Iterator[SettingsAssignment]:
        """Yield the ordered settings writes for one reload.

        Pure: ``target`` is inspected but never mutated, so the
        desired-vs-applied invariant (restart-required skipping, optional
        ``""`` -> ``None``, Path coercion) is unit-testable without the
        process-wide singleton or a database. :meth:`_apply_to_settings` is the
        only writer.
        """
        target = settings if target is None else target
        for key in SECRET_KEYS:
            if not hasattr(target, key):
                raise ConfigError(f"config key {key} has no Settings field")
            spec = CONFIG_SPECS[key]
            if not initial and spec.restart_required:
                continue
            secret_value = self._secret_values.get(key, "")
            yield SettingsAssignment(key, secret_value, secret_value, True)
        for key, value in self._values.items():
            if key not in CONFIG_SPECS:
                raise ConfigError(f"config key {key} is not registered")
            if not hasattr(target, key):
                raise ConfigError(f"config key {key} has no Settings field")
            spec = CONFIG_SPECS[key]
            if not initial and spec.restart_required:
                continue
            # Track the persisted representation so "" is not reported as a
            # pending restart just because the legacy consumer sees None.
            applied_value = value
            if spec and spec.optional and value == "":
                value = None
            if isinstance(getattr(target, key), Path) and isinstance(value, str):
                value = Path(value)
            yield SettingsAssignment(key, value, applied_value, False)

    def _apply_to_settings(self, *, initial: bool, target: Any = None) -> None:
        """Overlay DB values onto a settings-like target.

        On the initial load every value is applied. On later reloads only keys
        marked ``restart_required=False`` are applied: startup-bound components
        keep their constructor-time snapshots for everything else. The decision
        lives in :meth:`_iter_settings_overlay`; this method is the single
        writer and the only place that records applied state.
        """
        target = settings if target is None else target
        for assignment in self._iter_settings_overlay(initial=initial, target=target):
            setattr(target, assignment.key, assignment.value)
            if assignment.secret:
                self._applied_secrets[assignment.key] = assignment.applied_value
            else:
                self._applied_values[assignment.key] = assignment.applied_value
        # Publish only after the whole plan applied: a failed overlay leaves
        # the previous snapshot (and revision) visible to readers.
        self._publish_snapshot()

    async def _seed_if_empty(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Insert any missing registry rows (idempotent across restarts/replicas).

        Legacy ``GATEWAY_*`` values are imported here only for rows that do not
        exist yet: this is the upgrade/seed path, not a runtime config source.
        """
        legacy_values, legacy_secrets = legacy_env_seed_values(self._master_key)
        async with factory() as db:
            state = await db.get(ConfigState, STATE_ID)
            existing_config = set((await db.execute(select(AppConfig.key))).scalars().all())
            existing_secrets = set((await db.execute(select(AppSecret.key))).scalars().all())

            if state is None:
                db.add(ConfigState(id=STATE_ID, revision=1))

            added = 0
            for key, spec in CONFIG_SPECS.items():
                if spec.secret:
                    if key in existing_secrets:
                        continue
                    if key in legacy_secrets:
                        ciphertext, hint = legacy_secrets[key]
                    else:
                        seed = getattr(settings, key, "") or ""
                        if not seed:
                            if key in ("approval_secret", "csrf_secret"):
                                # Signing keys are required (HITL decision links,
                                # CSRF tokens); generate once, keep encrypted in DB.
                                seed = pysecrets.token_urlsafe(32)
                            else:
                                continue  # no row until an operator sets the secret
                        ciphertext = secret_crypto.encrypt(seed, self._master_key)
                        hint = secret_crypto.hint_for(seed)
                    db.add(
                        AppSecret(
                            key=key,
                            ciphertext=ciphertext,
                            hint=hint,
                            revision=1,
                            updated_by="bootstrap",
                        )
                    )
                else:
                    if key in existing_config:
                        continue
                    seed_value = (
                        legacy_values[key] if key in legacy_values else spec.validate(spec.default)
                    )
                    db.add(
                        AppConfig(
                            key=key,
                            value=seed_value,
                            revision=1,
                            updated_by="bootstrap",
                        )
                    )
                added += 1

            if added == 0 and state is not None:
                return
            try:
                await db.commit()
            except IntegrityError:
                # Another replica seeded concurrently; its rows are authoritative.
                await db.rollback()
                return
            logger.info("Seeded %d missing config row(s)", added)

    # -- writes ------------------------------------------------------------
    async def update(
        self,
        changes: dict[str, Any],
        *,
        expected_revision: int,
        actor: str,
        secret_changes: dict[str, str | None] | None = None,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> int:
        """Validate and atomically apply a set of config/secret changes.

        ``secret_changes`` is the draft-save path for write-only secrets: a
        string sets/replaces the value, ``None`` clears the stored row. Values and
        secrets commit in one transaction under one revision bump, so a section
        save is all-or-nothing. Returns the new global revision.
        ``expected_revision`` is required and checked while holding a row lock,
        so concurrent writers cannot both win.
        """
        secret_changes = dict(secret_changes or {})
        if not changes and not secret_changes:
            raise ConfigError("no changes supplied")

        validated: dict[str, Any] = {}
        for key, value in changes.items():
            spec: ConfigSpec | None = CONFIG_SPECS.get(key)
            if spec is None:
                raise ConfigError(f"unknown config key: {key}")
            if spec.secret:
                raise ConfigError(f"{key} is a secret; use secret_changes")
            try:
                validated[key] = spec.validate(value)
            except (ValueError, TypeError) as exc:
                raise ConfigError(str(exc)) from exc

        validated_secrets: dict[str, str | None] = {}
        for key, value in secret_changes.items():
            spec = CONFIG_SPECS.get(key)
            if spec is None:
                raise ConfigError(f"unknown config key: {key}")
            if not spec.secret:
                raise ConfigError(f"{key} is not a secret")
            if value is not None:
                if not isinstance(value, str):
                    raise ConfigError(f"{key} must be a string")
                if not value:
                    raise ConfigError(f"secret value cannot be empty; use null to remove {key}")
            validated_secrets[key] = value

        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("ConfigStore has no session factory")

        candidate = {key: spec.default for key, spec in CONFIG_SPECS.items() if not spec.secret}
        candidate.update(self._values)
        candidate.update({k: v for k, v in validated.items() if k not in SECRET_KEYS})
        try:
            validate_config_snapshot(candidate)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CONFIG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_config,
                    conflict_error=_config_conflict,
                )

                for key, value in validated.items():
                    config_row = await db.get(AppConfig, key)
                    if config_row is None:
                        db.add(
                            AppConfig(
                                key=key,
                                value=value,
                                revision=current + 1,
                                updated_by=actor,
                            )
                        )
                    else:
                        config_row.value = value
                        config_row.revision = current + 1
                        config_row.updated_by = actor

                for key, secret_value in validated_secrets.items():
                    secret_row = await db.get(AppSecret, key)
                    if secret_value is None:
                        if secret_row is not None:
                            await db.delete(secret_row)
                        continue
                    blob = secret_crypto.encrypt(secret_value, self._master_key)
                    hint = secret_crypto.hint_for(secret_value)
                    if secret_row is None:
                        db.add(
                            AppSecret(
                                key=key,
                                ciphertext=blob,
                                hint=hint,
                                revision=current + 1,
                                updated_by=actor,
                            )
                        )
                    else:
                        secret_row.ciphertext = blob
                        secret_row.hint = hint
                        secret_row.revision = current + 1
                        secret_row.updated_by = actor

                # NOTIFY is delivered on commit, so every replica sees it.
                new_revision = await bump_revision(db, CONFIG_RESOURCE, current)

        await self.reload(factory)
        return new_revision

    async def rewrap_secrets(
        self,
        old_key: bytes,
        new_key: bytes,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> int:
        """Re-wrap every stored secret under a new master key.

        Returns the number of secrets re-wrapped. Used when rotating
        ``MCP_GATEWAY_MASTER_KEY`` (via ``python -m mcp_gateway.bootstrap --rewrap``).
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("ConfigStore has no session factory")
        count = 0
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CONFIG_RESOURCE,
                    None,
                    missing_error=_missing_config,
                )
                rows = (await db.execute(select(AppSecret))).scalars().all()
                for row in rows:
                    row.ciphertext = secret_crypto.rewrap(row.ciphertext, old_key, new_key)
                    count += 1
                # MCP env secrets share the master key (mcps/env_secrets.py);
                # re-wrap their {"__enc": ...} wrappers in the same pass.
                # Local import: env_secrets pulls in the runtime package.
                from mcp_gateway.mcps.env_secrets import (
                    ENCRYPTED_ENV_KEY,
                    is_encrypted_env_value,
                )

                for mcp_row in (await db.execute(select(Mcp))).scalars().all():
                    if not mcp_row.env:
                        continue
                    rewrapped = dict(mcp_row.env)
                    changed = False
                    for env_name, env_value in rewrapped.items():
                        if is_encrypted_env_value(env_value):
                            rewrapped[env_name] = {
                                ENCRYPTED_ENV_KEY: secret_crypto.rewrap(
                                    env_value[ENCRYPTED_ENV_KEY], old_key, new_key
                                )
                            }
                            changed = True
                            count += 1
                    if changed:
                        mcp_row.env = rewrapped
                await bump_revision(db, CONFIG_RESOURCE, current)
        if count:
            self._master_key = new_key
            await self.reload(factory, initial=True)
        return count

    async def delete_secret(
        self,
        key: str,
        *,
        expected_revision: int,
        actor: str,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> int:
        """Delete a secret from the database.

        Returns the new global revision. ``expected_revision`` is required and
        checked while holding a row lock, so concurrent writers cannot both win.
        """
        if key not in SECRET_KEYS:
            raise ConfigError(f"unknown secret key: {key}")
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("ConfigStore has no session factory")

        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CONFIG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_config,
                    conflict_error=_config_conflict,
                )

                row = await db.get(AppSecret, key)
                if row is not None:
                    await db.delete(row)

                new_revision = await bump_revision(db, CONFIG_RESOURCE, current)

        await self.reload(factory)
        return new_revision


async def reload_on_notification(store: ConfigStore, revision: int) -> None:
    """Reload the snapshot when a NOTIFY arrives with a newer revision."""
    await reload_on_revision_notification(
        store,
        revision,
        error_type=ConfigError,
        ignoring_label="config",
        reloaded_label="config",
        warning_label="Config",
        log=logger,
    )
