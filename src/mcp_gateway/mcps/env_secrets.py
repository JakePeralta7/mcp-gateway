"""Encryption at rest for secret values in ``Mcp.env`` (JSONB).

Stored format is self-describing, so no schema change is needed: each value
in the ``mcps.env`` dict is either

* a plaintext string — non-secret values, and legacy rows written before
  encryption was introduced, or
* ``{"__enc": "<ciphertext>"}`` — a catalog-declared secret value sealed with
  the same envelope scheme as ``app_secrets``
  (:mod:`mcp_gateway.secrets`, same bootstrap master key via
  :class:`~mcp_gateway.config_store.ConfigStore`).

The read path accepts both shapes transparently; the write path always
encrypts non-empty values for keys the catalog entry flags ``secret``.
Non-secret values stay plaintext by design (URLs/timeouts are proofread in
the admin UI); arbitrary undeclared keys are therefore *not* encrypted here,
which is why the ``container_json`` snapshot strips every env value instead
(see ``api/mcps.py``): the snapshot is a fallback/display copy only, and
launch paths overlay the decrypted ``Mcp.env`` on top of it.

The master key is fetched lazily — only when a stored value actually needs
encrypting/decrypting — so plaintext-only envs (legacy rows, unit tests)
never require a configured ``ConfigStore``. The helpers accept an injected
:class:`~mcp_gateway.config_reader.MasterKeyProvider`; the singleton is only
the default.
"""

from __future__ import annotations

from typing import Any

from mcp_gateway import secrets as secret_crypto
from mcp_gateway.config_reader import MasterKeyProvider
from mcp_gateway.mcps.runtime import ContainerConfig

ENCRYPTED_ENV_KEY = "__enc"


def _master_key(provider: MasterKeyProvider | None = None) -> bytes:
    if provider is not None:
        return provider.master_key
    from mcp_gateway.config_store import ConfigStore

    return ConfigStore.instance().master_key


def is_encrypted_env_value(value: Any) -> bool:
    """Whether a stored env value is an encrypted-secret wrapper."""
    return (
        isinstance(value, dict)
        and set(value) == {ENCRYPTED_ENV_KEY}
        and isinstance(value[ENCRYPTED_ENV_KEY], str)
    )


def encrypted_env_names(env: dict[str, Any] | None) -> set[str]:
    """Names whose stored value is an encrypted wrapper."""
    if not env:
        return set()
    return {name for name, value in env.items() if is_encrypted_env_value(value)}


def encrypt_env_for_storage(
    env: dict[str, Any] | None,
    secret_names: frozenset[str] | set[str],
    *,
    key_provider: MasterKeyProvider | None = None,
) -> dict[str, Any]:
    """Return the at-rest shape of ``env``: secret values envelope-encrypted.

    Already-encrypted wrappers pass through untouched (preserve-on-omit
    merges carry them), non-secret values stay plaintext, and an empty
    secret stays ``""`` (an explicit clear, not a credential).

    Our own writers only ever produce strings (API input is validated
    ``dict[str, str]``) and exact ``{"__enc": str}`` wrappers, so any other
    dict reaching here can only be malformed data written directly to the
    DB. Fail closed on it, exactly as the decrypt path does, rather than
    storing a shape no reader can interpret.
    """
    if not env:
        return {}
    needs_key = any(
        name in secret_names and isinstance(value, str) and value for name, value in env.items()
    )
    key = _master_key(key_provider) if needs_key else None
    stored: dict[str, Any] = {}
    for name, value in env.items():
        if isinstance(value, dict) and not is_encrypted_env_value(value):
            raise secret_crypto.SecretsError(
                f"malformed encrypted env value for {name!r}: "
                "expected a string or a single-key __enc wrapper"
            )
        if key is not None and name in secret_names and isinstance(value, str) and value:
            stored[name] = {ENCRYPTED_ENV_KEY: secret_crypto.encrypt(value, key)}
        else:
            stored[name] = value
    return stored


def decrypt_env_from_storage(
    env: dict[str, Any] | None, *, key_provider: MasterKeyProvider | None = None
) -> dict[str, str]:
    """Return plaintext env values, decrypting any encrypted wrappers.

    Legacy plaintext strings pass through unchanged. Raises
    :class:`~mcp_gateway.secrets.SecretsError` if a wrapped value cannot be
    decrypted with the current master key, rather than silently handing
    ciphertext to a container. Any other dict value (a near-shape wrapper
    such as ``{"__enc": "x", "extra": 1}`` or ``{"__enc": 123}``) also
    raises: detection is fail-closed, never a ``str(value)`` coercion of
    malformed stored data into a container env.
    """
    if not env:
        return {}
    key: bytes | None = None
    values: dict[str, str] = {}
    for name, value in env.items():
        if is_encrypted_env_value(value):
            if key is None:
                key = _master_key(key_provider)
            values[name] = secret_crypto.decrypt(value[ENCRYPTED_ENV_KEY], key)
        elif isinstance(value, str):
            values[name] = value
        elif isinstance(value, dict):
            raise secret_crypto.SecretsError(
                f"malformed encrypted env value for {name!r}: "
                "expected a string or a single-key __enc wrapper"
            )
        else:
            values[name] = str(value)
    return values


def config_with_stored_env(
    cfg: ContainerConfig,
    env: dict[str, Any] | None,
    *,
    key_provider: MasterKeyProvider | None = None,
) -> ContainerConfig:
    """Overlay decrypted ``Mcp.env`` values onto a snapshot-derived config.

    ``container_json`` snapshots store no env values (keys only, masked), so
    a launch that falls back to the snapshot because the catalog entry is
    gone takes its env from the ``mcps.env`` column instead. Keys that only
    exist in a legacy snapshot keep their snapshotted value; keys the user
    set always win.
    """
    stored = decrypt_env_from_storage(env, key_provider=key_provider)
    if not stored:
        return cfg
    return cfg.model_copy(update={"env": {**cfg.env, **stored}})
