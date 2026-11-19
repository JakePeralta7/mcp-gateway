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
import tempfile
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.config import settings
from mcp_gateway.db.models import TrustedCA

logger = logging.getLogger(__name__)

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

    Volume mode (``GATEWAY_CA_BUNDLE_VOLUME``) writes into the shared volume
    mounted at ``/etc/mcp-gateway``; otherwise an explicit
    ``GATEWAY_CA_BUNDLE_PATH`` or the platform temp dir is used.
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
        path.write_text(bundle, encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to write MCP CA bundle to %s: %s", path, exc)
        return None
    logger.info("Wrote MCP CA bundle with %d custom CA(s) to %s", len(cas), path)
    return str(path)


async def refresh_ca_bundle(db: AsyncSession) -> str | None:
    """Re-query the TrustedCA table and rewrite the host-side bundle."""
    cas = (await db.execute(select(TrustedCA))).scalars().all()
    return write_ca_bundle(cas)
