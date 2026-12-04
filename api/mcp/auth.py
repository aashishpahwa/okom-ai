"""Who is calling the MCP server, and what they may do.

Two credentials reach `/mcp`: a personal access token (`okom_pat_…`) and an opaque OAuth
access token issued by `api/mcp/oauth.py`. Both resolve to an `Actor`: the same
`CurrentUser` the REST API uses, plus the scopes the credential carries and, optionally,
the one workspace it is pinned to.

A Better Auth JWT is deliberately not accepted here. The MCP spec forbids a resource
server from accepting tokens minted for another audience, and keeping the browser session
out of the agent door means a leaked session cookie is not also an agent credential.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from api.auth import CurrentUser
from api.deps import WorkspaceContext
from core.config import get_settings
from core.errors import Forbidden, NotFound, Unauthorized
from core.repositories import agent_access, workspaces


@dataclass(slots=True)
class Actor:
    user: CurrentUser
    scopes: list[str] = field(default_factory=list)
    # 'pat:<id>' or 'grant:<id>', for the audit trail.
    credential: str = ""
    client_name: str = ""
    # When set, every call is confined to this workspace.
    workspace_id: str | None = None

    def has(self, scope: str) -> bool:
        return scope in self.scopes


# Tests, and any in-process caller, set the actor directly rather than minting a token.
actor_override: ContextVar[Actor | None] = ContextVar("okom_actor_override", default=None)


class OkomTokenVerifier:
    """The SDK's `TokenVerifier` protocol over both credential tables."""

    async def verify_token(self, token: str) -> AccessToken | None:
        settings = get_settings()
        if token.startswith(agent_access.PAT_PREFIX):
            row = await agent_access.resolve_pat(token)
            if row is None:
                return None
            credential = f"pat:{row['id']}"
            client_id = f"pat:{row['id']}"
            client_name = f"Token “{row['name']}”"
        else:
            row = await agent_access.resolve_access_token(token)
            if row is None:
                return None
            credential = f"grant:{row['grant_id']}"
            client_id = str(row["client_id"])
            client_name = str(row.get("client_name") or "an MCP client")

        expires: datetime | None = row.get("expires_at")
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=list(row["scopes"] or []),
            expires_at=int(expires.timestamp()) if expires else None,
            resource=settings.mcp_public_url,
            subject=str(row["user_id"]),
            claims={
                "user_id": str(row["user_id"]),
                "auth_user_id": str(row.get("auth_user_id") or ""),
                "email": str(row.get("email") or ""),
                "name": str(row.get("user_name") or ""),
                "credential": credential,
                "client_name": client_name,
                "workspace_id": str(row["workspace_id"]) if row.get("workspace_id") else None,
            },
        )


def current_actor() -> Actor:
    """The caller behind the current tool call. Raises Unauthorized outside a request."""
    override = actor_override.get()
    if override is not None:
        return override
    token = get_access_token()
    if token is None or not token.claims:
        raise Unauthorized("Not signed in.")
    claims: dict[str, Any] = token.claims
    return Actor(
        user=CurrentUser(
            id=claims["user_id"],
            auth_user_id=claims.get("auth_user_id", ""),
            email=claims.get("email", ""),
            name=claims.get("name", ""),
        ),
        scopes=list(token.scopes),
        credential=claims.get("credential", ""),
        client_name=claims.get("client_name", ""),
        workspace_id=claims.get("workspace_id"),
    )


def require_scope(actor: Actor, scope: str) -> None:
    if not actor.has(scope):
        raise Forbidden(
            f"This connection does not have the {scope} scope. Reconnect Okom from "
            "Settings › Connections and grant it, or ask the person to do this step in the app.",
            scope=scope,
        )


async def visible_workspaces(actor: Actor) -> list[dict[str, Any]]:
    rows = await workspaces.list_for_user(actor.user.id)
    if actor.workspace_id:
        rows = [row for row in rows if row["id"] == actor.workspace_id]
    return rows


async def resolve_workspace(actor: Actor, workspace_id: str | None) -> WorkspaceContext:
    """The tenancy gate for tools, one call away from the REST API's.

    Resolves the default when the caller belongs to exactly one workspace, refuses any id
    outside a pinned credential's workspace, then runs the same membership check every
    REST route runs.
    """
    if actor.workspace_id:
        if workspace_id and workspace_id != actor.workspace_id:
            raise Forbidden("This connection is limited to one workspace.")
        workspace_id = actor.workspace_id

    if not workspace_id:
        rows = await workspaces.list_for_user(actor.user.id)
        if not rows:
            raise NotFound(
                "You do not belong to any workspace yet. Create one in the Okom app first."
            )
        if len(rows) > 1:
            names = ", ".join(f"{row['name']} ({row['id']})" for row in rows)
            raise Forbidden(f"Pass workspace_id. You belong to more than one: {names}.")
        workspace_id = rows[0]["id"]

    role = await workspaces.require_member(workspace_id, actor.user.id)
    return WorkspaceContext(workspace_id=workspace_id, user=actor.user, role=role)
