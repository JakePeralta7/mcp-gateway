"""Public HTTP skill catalog routes.

Clients fetch these URLs with plain GET requests and send no auth headers;
the opaque path token is the access mechanism. Never log or audit the token.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from mcp_gateway.proxy.audit import details, record_audit
from mcp_gateway.skills.catalog import SKILL_FILE
from mcp_gateway.skills.catalog_store import HostedCatalog, HostedSkill, skill_catalog_store

router = APIRouter(prefix="/.well-known/skills", tags=["skill-catalog"])

_NO_STORE = {"Cache-Control": "no-store"}


def _content_type(path: str) -> str:
    suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {
        "md": "text/markdown; charset=utf-8",
        "markdown": "text/markdown; charset=utf-8",
        "txt": "text/plain; charset=utf-8",
        "json": "application/json",
        "yaml": "application/yaml",
        "yml": "application/yaml",
    }.get(suffix, "application/octet-stream")


async def _audit_read(
    request: Request, entry: HostedSkill, operation: str, **fields: object
) -> None:
    await record_audit(
        actor_type="skill_catalog",
        actor_id=None,
        operation=operation,
        details=details(
            skill_catalog_id=entry.id,
            skill_name=entry.name,
            **fields,
        ),
        workspace_id=entry.workspace_id,
    )


async def _audit_catalog(
    request: Request, catalog: HostedCatalog, operation: str, **fields: object
) -> None:
    await record_audit(
        actor_type="skill_catalog",
        actor_id=None,
        operation=operation,
        details=details(skill_catalog_id=catalog.entry_id, **fields),
        workspace_id=catalog.workspace_id,
    )


@router.get("/{token}/index.json")
async def skill_catalog_index(token: str, request: Request) -> JSONResponse:
    """Serve every enabled skill visible through one opaque catalog token."""
    catalog = skill_catalog_store.get_by_token(token)
    if catalog is None:
        raise HTTPException(status_code=404, detail="skill catalog not found")
    skills = skill_catalog_store.skills_for_catalog(catalog)
    await _audit_catalog(
        request,
        catalog,
        "skill_catalog_index_served",
        skill_count=len(skills),
    )
    return JSONResponse(
        content={
            "skills": [
                {
                    "name": item.name,
                    "version": item.version,
                    "files": [file.path for file in item.files],
                }
                for item in skills
            ]
        },
        headers=_NO_STORE,
    )


@router.get("/{token}/{name}/{file_path:path}")
async def skill_catalog_file(token: str, name: str, file_path: str, request: Request) -> Response:
    """Serve one validated skill file from the catalog."""
    catalog = skill_catalog_store.get_by_token(token)
    if catalog is None:
        raise HTTPException(status_code=404, detail="skill file not found")
    entry = next(
        (item for item in skill_catalog_store.skills_for_catalog(catalog) if item.name == name),
        None,
    )
    if entry is None:
        raise HTTPException(status_code=404, detail="skill file not found")
    known = {file.path for file in entry.files}
    if file_path not in known:
        raise HTTPException(status_code=404, detail="skill file not found")

    content = (
        entry.manifest
        if file_path == SKILL_FILE
        else await skill_catalog_store.read_file(entry.id, file_path)
    )
    if content is None:
        raise HTTPException(status_code=404, detail="skill file not found")
    await _audit_read(
        request, entry, "skill_catalog_file_served", file_path=file_path
    )
    return Response(
        content=content,
        media_type=_content_type(file_path),
        headers=_NO_STORE,
    )
