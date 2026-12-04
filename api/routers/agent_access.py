"""Settings › Connections: personal access tokens, connected agents, the audit log, and
the consent endpoint the SPA posts to when an MCP client asks to connect.

Everything here is a person acting on their own credentials with a Better Auth session.
The MCP server itself never accepts that session; see api/mcp/auth.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from api.auth import CurrentUser, get_current_user
from api.deps import WorkspaceContext, get_workspace_context
from api.mcp.oauth import decide_consent, read_consent_request
from core.config import get_settings
from core.errors import Forbidden
from core.repositories import agent_access, workspaces

router = APIRouter(tags=["agent-access"])


class ConnectInfo(BaseModel):
    mcp_url: str
    issuer: str
    scopes: dict[str, str]


@router.get("/agent-access/connect", response_model=ConnectInfo)
async def connect_info(_user: CurrentUser = Depends(get_current_user)) -> dict[str, Any]:
    """What to paste into a client: the URL, and the scopes in plain words."""
    settings = get_settings()
    return {
        "mcp_url": settings.mcp_public_url,
        "issuer": settings.issuer_url,
        "scopes": agent_access.SCOPE_DESCRIPTIONS,
    }


# ─── Personal access tokens ──────────────────────────────────────────────────


class CreateTokenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(default_factory=lambda: list(agent_access.SCOPES))
    workspace_id: str | None = None
    # None means the token never expires. The UI defaults to 90 days.
    expires_in_days: int | None = Field(default=agent_access.PAT_DEFAULT_DAYS, ge=1, le=365)


@router.get("/agent-access/tokens")
async def list_tokens(user: CurrentUser = Depends(get_current_user)) -> list[dict[str, Any]]:
    return await agent_access.list_pats(user.id)


@router.post("/agent-access/tokens", status_code=201)
async def create_token(
    body: CreateTokenRequest, user: CurrentUser = Depends(get_current_user)
) -> dict[str, Any]:
    """Mint a token. The response is the only time the token itself is shown."""
    if body.workspace_id:
        await workspaces.require_member(body.workspace_id, user.id)
    return await agent_access.create_pat(
        user.id,
        name=body.name,
        scopes=body.scopes,
        workspace_id=body.workspace_id,
        expires_in_days=body.expires_in_days,
    )


@router.delete("/agent-access/tokens/{token_id}", status_code=204)
async def revoke_token(token_id: str, user: CurrentUser = Depends(get_current_user)) -> None:
    await agent_access.revoke_pat(user.id, token_id)


# ─── Connected agents (OAuth grants) ─────────────────────────────────────────


@router.get("/agent-access/connections")
async def list_connections(user: CurrentUser = Depends(get_current_user)) -> list[dict[str, Any]]:
    return await agent_access.list_grants(user.id)


@router.delete("/agent-access/connections/{grant_id}", status_code=204)
async def revoke_connection(grant_id: str, user: CurrentUser = Depends(get_current_user)) -> None:
    await agent_access.revoke_grant(user.id, grant_id)


# ─── Audit log ───────────────────────────────────────────────────────────────


@router.get("/workspaces/{workspace_id}/agent-actions")
async def list_agent_actions(
    limit: int = Query(default=50, le=200),
    offset: int = 0,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    """What agents did in this workspace, newest first."""
    return await agent_access.list_actions(ctx.workspace_id, limit=limit, offset=offset)


# ─── Consent ─────────────────────────────────────────────────────────────────


class ConsentPreview(BaseModel):
    client_id: str
    client_name: str
    redirect_host: str
    is_loopback: bool
    scopes: list[str]
    scope_descriptions: dict[str, str]
    workspaces: list[dict[str, Any]]


@router.get("/oauth/consent", response_model=ConsentPreview)
async def consent_preview(
    request: str, user: CurrentUser = Depends(get_current_user)
) -> dict[str, Any]:
    """What the consent page shows: who is asking, for what, and where the code goes."""
    from urllib.parse import urlparse

    payload = read_consent_request(request)
    redirect = urlparse(str(payload["redirect_uri"]))
    host = redirect.hostname or ""
    rows = await workspaces.list_for_user(user.id)
    return {
        "client_id": payload["client_id"],
        "client_name": payload.get("client_name") or "An MCP client",
        "redirect_host": host + (f":{redirect.port}" if redirect.port else ""),
        "is_loopback": host in {"127.0.0.1", "localhost", "::1"},
        "scopes": list(payload.get("scopes") or agent_access.SCOPES),
        "scope_descriptions": agent_access.SCOPE_DESCRIPTIONS,
        "workspaces": [{"id": row["id"], "name": row["name"]} for row in rows],
    }


class ConsentDecision(BaseModel):
    request: str
    approve: bool
    scopes: list[str] | None = None
    workspace_id: str | None = None


@router.post("/oauth/consent")
async def consent_decide(
    body: ConsentDecision, user: CurrentUser = Depends(get_current_user)
) -> dict[str, str]:
    """Record the decision. Returns where the browser should go next."""
    if body.approve and body.scopes is not None and not body.scopes:
        raise Forbidden("Grant at least one scope, or decline.")
    redirect_to = await decide_consent(
        user.id,
        signed_request=body.request,
        approve=body.approve,
        scopes=body.scopes,
        workspace_id=body.workspace_id,
    )
    return {"redirect_to": redirect_to}
