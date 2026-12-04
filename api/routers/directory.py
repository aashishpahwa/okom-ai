"""Who runs a company, by domain, for a workspace member."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from api.deps import WorkspaceContext, get_workspace_context
from api.services import directory as directory_service

router = APIRouter(prefix="/workspaces/{workspace_id}/directory", tags=["directory"])


@router.get("/{domain}")
async def people_at(
    domain: str,
    roles: list[str] | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=25),
    _: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """The people the directory names at this company, most senior first, with the
    evidence for each. Addresses are not returned here; a campaign step hands one over."""
    return await directory_service.people_at(domain, roles=roles, limit=limit)
