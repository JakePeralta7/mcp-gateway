"""Admin API: trusted CA certificate management."""

from __future__ import annotations

import hashlib
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config import settings
from mcp_gateway.db.models import TrustedCA
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.ca_bundle import refresh_ca_bundle, set_gateway_ca_bundle
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.proxy.audit import AuditContext, details, record_audit

router = APIRouter(
    prefix="/api/admin/settings/trusted-cas",
    tags=["admin-trusted-cas"],
    dependencies=[Depends(require_admin)],
)


def _manager(request: Request) -> McpManager:
    return request.app.state.manager


def _apply_bundle(request: Request, path: str | None) -> None:
    """Point containers and the gateway's own OIDC clients at the new bundle."""
    _manager(request).set_ca_bundle_path(path)
    set_gateway_ca_bundle(path)
    validator = getattr(request.app.state, "jwt_validator", None)
    if validator is not None:
        validator.set_ssl_verify(path or settings.oidc_ssl_verify)


_PEM_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.DOTALL
)


class TrustedCAIn(BaseModel):
    name: str
    content: str


class TrustedCAOut(BaseModel):
    id: int
    name: str
    fingerprint: str
    created_at: str


class TrustedCADetailOut(TrustedCAOut):
    content: str


def _fingerprint(pem: str) -> str:
    normalized = "\n".join(pem.strip().splitlines())
    return hashlib.sha256(normalized.encode()).hexdigest()


@router.get("", response_model=list[TrustedCAOut])
async def list_trusted_cas(db: AsyncSession = Depends(get_session)) -> list[TrustedCAOut]:
    stmt = select(TrustedCA).order_by(TrustedCA.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return [
        TrustedCAOut(
            id=r.id,
            name=r.name,
            fingerprint=r.fingerprint,
            created_at=r.created_at.isoformat(),
        )
        for r in rows
    ]


@router.post("", status_code=201, response_model=TrustedCAOut)
async def create_trusted_ca(
    body: TrustedCAIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> TrustedCAOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")

    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="certificate content is required")
    if len(content) > 256 * 1024:
        raise HTTPException(status_code=400, detail="certificate too large (max 256 KiB)")
    if not _PEM_RE.search(content):
        raise HTTPException(status_code=400, detail="content must be PEM-encoded certificate(s)")

    fp = _fingerprint(content)
    clash = (
        await db.execute(select(TrustedCA).where(TrustedCA.fingerprint == fp))
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="this certificate already exists")

    ca = TrustedCA(name=name, content=content, fingerprint=fp)
    db.add(ca)
    await db.commit()
    await db.refresh(ca)
    # Rewrite the CA bundle so future reconnects and OIDC calls trust the new CA.
    _apply_bundle(request, await refresh_ca_bundle(db))
    await record_audit(
        ctx=AuditContext.from_request(
            request, actor_type="admin", actor_id=str(request.state.admin_user_id)
        ),
        operation="trusted_ca_created",
        details=details(ca_id=ca.id, ca_name=ca.name, fingerprint=ca.fingerprint),
    )
    return TrustedCAOut(
        id=ca.id,
        name=ca.name,
        fingerprint=ca.fingerprint,
        created_at=ca.created_at.isoformat(),
    )


@router.get("/{ca_id}", response_model=TrustedCADetailOut)
async def get_trusted_ca(ca_id: int, db: AsyncSession = Depends(get_session)) -> TrustedCADetailOut:
    ca = await db.get(TrustedCA, ca_id)
    if ca is None:
        raise HTTPException(status_code=404, detail="not found")
    return TrustedCADetailOut(
        id=ca.id,
        name=ca.name,
        fingerprint=ca.fingerprint,
        content=ca.content,
        created_at=ca.created_at.isoformat(),
    )


@router.delete("/{ca_id}", status_code=204)
async def delete_trusted_ca(
    ca_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    ca = await db.get(TrustedCA, ca_id)
    if ca is None:
        raise HTTPException(status_code=404, detail="not found")
    previous_name = ca.name
    fingerprint = ca.fingerprint
    await db.delete(ca)
    await db.commit()
    # Rewrite (or retire) the CA bundle; running containers pick up the change
    # on their next reconnect, and OIDC calls stop trusting the removed CA.
    _apply_bundle(request, await refresh_ca_bundle(db))
    await record_audit(
        ctx=AuditContext.from_request(
            request, actor_type="admin", actor_id=str(request.state.admin_user_id)
        ),
        operation="trusted_ca_deleted",
        details=details(ca_id=ca_id, ca_name=previous_name, fingerprint=fingerprint),
    )
