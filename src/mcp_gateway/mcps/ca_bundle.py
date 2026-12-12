"""Custom CA trust for MCP containers.

Builds a PEM bundle from the ``TrustedCA`` table (plus certifi's public root
store) and exposes the container-side path/env vars used to inject it. The
bundle is bind-mounted read-only into every MCP container and referenced via
the standard trust environment variables.

Why the public roots are included: ``SSL_CERT_FILE``, ``REQUESTS_CA_BUNDLE``
and ``CURL_CA_BUNDLE`` *replace* the default trust store instead of extending
it, so a custom-CAs-only bundle would make containers distrust ordinary
public TLS certificates. Prepending certifi's Mozilla bundle keeps the
default trust intact while adding the custom CAs. ``NODE_EXTRA_CA_CERTS`` is
additive by design and simply ignores the extra roots.
"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.config import settings
from mcp_gateway.db.models import TrustedCA

logger = logging.getLogger(__name__)

#: Host-side bundle currently trusted by the gateway's own OIDC HTTP clients.
#: Set at startup and whenever trusted CAs are added/removed. This is separate
#: from the manager's container-side path so OIDC calls can resolve it at
#: request time (routes are built before the lifespan loads the DB).
_gateway_ca_bundle: str | None = None

#: Where the bundle lives inside MCP containers. Deliberately neutral: it does
#: not shadow distro-managed stores like /etc/ssl/certs/ or /etc/ssl/cert.pem.
CONTAINER_CA_PATH = "/etc/mcp-gateway/ca-bundle.pem"

#: Mount point of the shared CA volume inside both the gateway container and
#: MCP containers (volume mode, see settings.ca_bundle_volume).
CONTAINER_CA_DIR = "/etc/mcp-gateway"

_TRUST_ENV_KEYS = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
)


def default_bundle_path() -> Path:
    """Host path of the generated bundle.

    Volume mode (``ca_bundle_volume`` in Settings) writes into the shared volume
    mounted at ``/etc/mcp-gateway``; otherwise an explicit ``ca_bundle_path`` or
    the platform temp dir is used.
    """
    if settings.ca_bundle_volume:
        return Path(CONTAINER_CA_DIR) / "ca-bundle.pem"
    if settings.ca_bundle_path:
        return Path(settings.ca_bundle_path)
    return Path(tempfile.gettempdir()) / "mcp-gateway-mcp-ca-bundle.pem"


def ca_env_vars() -> dict[str, str]:
    """Trust env vars pointing MCP processes at the in-container bundle."""
    return {key: CONTAINER_CA_PATH for key in _TRUST_ENV_KEYS}


def _public_roots() -> str:
    """certifi's Mozilla CA bundle, or '' when certifi is unavailable."""
    try:
        import certifi

        return Path(certifi.where()).read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - any failure just means no public roots
        logger.warning(
            "certifi is unavailable; the MCP CA bundle will contain only custom "
            "CAs. Runtimes that replace their trust store via SSL_CERT_FILE / "
            "REQUESTS_CA_BUNDLE will then distrust public CAs."
        )
        return ""


def write_ca_bundle(cas: Sequence[TrustedCA]) -> str | None:
    """Write the host-side bundle for the given CAs.

    Returns the bundle path when at least one CA exists (and the write
    succeeded), otherwise ``None`` — meaning nothing should be injected into
    containers.
    """
    if not cas:
        return None

    parts = [_public_roots()]
    parts.extend(ca.content.strip() for ca in cas)
    bundle = "\n".join(part for part in parts if part) + "\n"

    path = default_bundle_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomically(path, bundle)
    except OSError as exc:
        logger.warning("Failed to write MCP CA bundle to %s: %s", path, exc)
        return None
    logger.info("Wrote MCP CA bundle with %d custom CA(s) to %s", len(cas), path)
    return str(path)


def _write_atomically(path: Path, content: str) -> None:
    """Write ``content`` via a temp file in the same dir + ``os.replace``.

    The bundle lives on a shared volume that MCP containers read at launch;
    a direct overwrite could expose a partially written PEM. The temp file
    is fsynced before the atomic replace and the destination's previous
    mode (or 0644 for a new file, matching the old ``write_text`` default)
    is preserved.
    """
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        mode = 0o644
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:  # Windows: mode bits are best-effort only
            logger.debug("ca_bundle_chmod_failed", exc_info=True)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    # fsync the directory so the rename itself is durable (best effort).
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        logger.debug("ca_bundle_dir_fsync_failed", exc_info=True)


async def refresh_ca_bundle(db: AsyncSession) -> str | None:
    """Re-query the TrustedCA table and rewrite the host-side bundle."""
    cas = (await db.execute(select(TrustedCA))).scalars().all()
    return write_ca_bundle(cas)


def set_gateway_ca_bundle(path: str | None) -> None:
    """Remember the bundle used by the gateway's own OIDC/JWKS TLS clients."""
    global _gateway_ca_bundle
    _gateway_ca_bundle = path


def oidc_ssl_verify() -> bool | str:
    """TLS verification for the gateway's OIDC HTTP clients.

    Trusted CAs from the database are honoured for login, token exchange and
    AS metadata too, not just for JWT/JWKS validation and MCP containers. A
    bundle path is returned when one is active; otherwise the configured
    boolean applies.
    """
    return _gateway_ca_bundle or settings.oidc_ssl_verify
