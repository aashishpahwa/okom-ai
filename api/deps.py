"""Shared FastAPI dependencies for workspace-scoped routes."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Path

from api.auth import CurrentUser, get_current_user
from core.repositories import workspaces


@dataclass(slots=True)
class WorkspaceContext:
    workspace_id: str
    user: CurrentUser
    role: str


async def get_workspace_context(
    workspace_id: str = Path(..., description="Workspace id"),
    user: CurrentUser = Depends(get_current_user),
) -> WorkspaceContext:
    """Resolve and authorise the workspace named in the path.

    Every workspace-scoped route depends on this. It is the actual tenancy gate: the API
    connects to Postgres as an owner role that bypasses RLS, so a route that reads a
    workspace id from the path without passing through here would happily serve another
    tenant's data.
    """
    role = await workspaces.require_member(workspace_id, user.id)
    return WorkspaceContext(workspace_id=workspace_id, user=user, role=role)


def require_role(minimum: str):  # noqa: ANN201 - returns a FastAPI dependency
    """Dependency factory for routes that need more than plain membership."""

    async def dependency(
        ctx: WorkspaceContext = Depends(get_workspace_context),
    ) -> WorkspaceContext:
        await workspaces.require_member(ctx.workspace_id, ctx.user.id, minimum_role=minimum)
        return ctx

    return dependency
