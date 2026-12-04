"""Workspace, membership, brand and credit endpoints.

The brand routes are the server side of onboarding: create a workspace with a website,
research runs in the background, the user reviews and corrects the result, and the
use_in_emails toggle lives here too.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, SecretStr

from api.auth import CurrentUser, get_current_user
from api.deps import WorkspaceContext, get_workspace_context, require_role
from api.schemas import (
    BrandResponse,
    CreateWorkspaceRequest,
    CreditSummary,
    MemberResponse,
    ResolveReplyDraftRequest,
    UpdateBrandRequest,
    UpdateWorkspaceRequest,
    WorkspaceResponse,
)
from api.services import inbox as inbox_service
from api.services import workspaces as workspaces_service
from core import db
from core.billing import credits, pricing
from core.config import get_settings
from core.errors import Forbidden, NotFound, ValidationError
from core.providers import credentials
from core.queue import queue
from core.repositories import admins, analytics, beta, brands, workspaces
from core.repositories import replies as replies_repo
from worker.handlers.brand import JOB_KIND as BRAND_RESEARCH_JOB

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.get("", response_model=list[WorkspaceResponse])
async def list_workspaces(user: CurrentUser = Depends(get_current_user)) -> list[dict[str, Any]]:
    return await workspaces.list_for_user(user.id)


@router.post("", response_model=WorkspaceResponse, status_code=201)
async def create_workspace(
    body: CreateWorkspaceRequest,
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """Create a workspace and, when a website was given, start researching the brand.

    Research is queued rather than awaited: it reads several pages and calls a model, which
    takes far longer than a signup request should.

    This is also the closed-beta gate. Sign-up itself is open (Better Auth owns it), so the
    first thing an uninvited account cannot do is get a workspace.
    """
    if get_settings().beta_gate_enabled and not await beta.has_access(user.id):
        raise Forbidden(
            "Okom is in closed beta. Redeem an invite code to create a workspace.",
            reason="beta_access_required",
        )

    workspace = await workspaces.create(body.name, user.id, website_url=body.website_url)

    # The welcome grant is once per account, so an operator's second workspace would open
    # on a zero balance and the brand research queued just below would refuse to run.
    # Their daily allowance is idempotent per workspace per day; applying it here rather
    # than at the next hourly tick means the workspace is funded before its first job.
    if user.is_admin and await admins.grant_daily_credits():
        # The row from the insert carries the balance as of the insert.
        workspace = await workspaces.get(workspace["id"])

    if body.website_url:
        brand = await brands.get_default(workspace["id"])
        if brand:
            await queue.enqueue(
                BRAND_RESEARCH_JOB,
                {"brand_id": brand["id"]},
                workspace_id=workspace["id"],
                priority=10,  # a user is watching this one
                dedupe_key=f"brand.research:{brand['id']}",
            )

    workspace["role"] = "owner"
    return workspace


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
async def get_workspace(ctx: WorkspaceContext = Depends(get_workspace_context)) -> dict[str, Any]:
    workspace = await workspaces.get(ctx.workspace_id)
    workspace["role"] = ctx.role
    return workspace


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
async def update_workspace(
    body: UpdateWorkspaceRequest,
    ctx: WorkspaceContext = Depends(require_role("admin")),
) -> dict[str, Any]:
    workspace = await workspaces_service.update_settings(ctx.workspace_id, **body.model_dump())
    workspace["role"] = ctx.role
    return workspace


# ─── Members ─────────────────────────────────────────────────────────────────


class ProviderKeyRequest(BaseModel):
    api_key: SecretStr
    secret: SecretStr = SecretStr("")


# The LLM vendors are deployment-selected (LLM_PROVIDER) and not yet something a workspace
# should be self-serving: the credential path stays live -- workspace_llm() still resolves a
# saved key -- but the settings UI has nothing to offer for it yet, so it is left off the
# list rather than inviting a client to configure something with no visible effect.
UNLISTED_PROVIDERS = {"openai", "anthropic", "openai_compatible"}


def _listed(status: list[dict[str, object]]) -> list[dict[str, object]]:
    return [row for row in status if row["provider"] not in UNLISTED_PROVIDERS]


@router.get("/{workspace_id}/provider-keys")
async def provider_keys(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, object]]:
    return _listed((await credentials.resolve(ctx.workspace_id)).status())


@router.put("/{workspace_id}/provider-keys/{provider}")
async def save_provider_key(
    provider: str,
    body: ProviderKeyRequest,
    ctx: WorkspaceContext = Depends(require_role("admin")),
) -> list[dict[str, object]]:
    await credentials.save(
        ctx.workspace_id, provider, body.api_key.get_secret_value(), body.secret.get_secret_value()
    )
    return _listed((await credentials.resolve(ctx.workspace_id)).status())


@router.get("/{workspace_id}/members", response_model=list[MemberResponse])
async def list_members(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await workspaces.list_members(ctx.workspace_id)


@router.delete("/{workspace_id}/members/{user_id}", status_code=204)
async def remove_member(
    user_id: str,
    ctx: WorkspaceContext = Depends(require_role("admin")),
) -> None:
    await workspaces.remove_member(ctx.workspace_id, user_id)


# ─── Brand ───────────────────────────────────────────────────────────────────


@router.get("/{workspace_id}/brand", response_model=BrandResponse)
async def get_brand(ctx: WorkspaceContext = Depends(get_workspace_context)) -> dict[str, Any]:
    """The default brand. The onboarding review screen polls this while research runs."""
    brand = await brands.get_default(ctx.workspace_id)
    if brand is None:
        raise NotFound("This workspace has no brand profile.")
    return brand


@router.get("/{workspace_id}/brands", response_model=list[BrandResponse])
async def list_brands(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await brands.list_for_workspace(ctx.workspace_id)


@router.patch("/{workspace_id}/brand/{brand_id}", response_model=BrandResponse)
async def update_brand(
    brand_id: str,
    body: UpdateBrandRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Save user corrections, or flip the use_in_emails toggle.

    Correcting this profile is the highest-leverage edit a customer can make: it feeds
    every email the workspace ever sends.
    """
    brand = await brands.get(brand_id)
    if brand["workspace_id"] != ctx.workspace_id:
        raise NotFound(f"Brand {brand_id} not found in this workspace")

    return await brands.update(brand_id, body.model_dump(exclude_unset=True))


@router.post("/{workspace_id}/brand/{brand_id}/research", response_model=BrandResponse)
async def rerun_brand_research(
    brand_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Re-research the site, for when positioning changes."""
    return await workspaces_service.rerun_brand_research(ctx.workspace_id, brand_id)


# ─── Credits ─────────────────────────────────────────────────────────────────


@router.get("/{workspace_id}/credits", response_model=CreditSummary)
async def get_credits(
    limit: int = Query(default=20, le=100),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    balance = await credits.balance(ctx.workspace_id)
    rows = await db.fetch(
        """
        SELECT delta, balance_after, reason, ref_type, created_at
        FROM credit_ledger WHERE workspace_id = $1
        ORDER BY created_at DESC LIMIT $2
        """,
        ctx.workspace_id,
        limit,
    )
    return {
        "balance": balance,
        "recent": db.to_dicts(rows),
        # What one contact costs, so the app can say what the balance buys.
        "result_price": pricing.result_price(pricing.CONTACT_FOUND),
    }


# ─── Dashboard and inbox ─────────────────────────────────────────────────────


@router.get("/{workspace_id}/overview")
async def workspace_overview(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Everything the dashboard shows, in one request.

    One endpoint rather than six, because a dashboard that fires six parallel requests
    paints in six stages and every one of them can fail on its own.
    """
    return await analytics.workspace_overview(ctx.workspace_id)


@router.get("/{workspace_id}/inbox")
async def workspace_inbox(
    campaign_id: str | None = None,
    unread_only: bool = False,
    label: str | None = None,
    needs_human: bool = False,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Replies from every campaign in one place.

    A reply is the only outcome cold outreach is actually for, and until now the product
    recorded them and showed them nowhere -- so the answer to "did this work?" lived in
    the customer's own mail client, next to the reply they had to answer by hand anyway.
    """
    if label and label not in replies_repo.LABELS:
        raise ValidationError(f"Unknown reply label {label!r}.")
    return await analytics.inbox(
        ctx.workspace_id,
        campaign_id=campaign_id,
        unread_only=unread_only,
        label=label,
        needs_human=needs_human,
        limit=limit,
        offset=offset,
    )


@router.post("/{workspace_id}/inbox/{message_id}/read", status_code=204)
async def mark_inbox_read(
    message_id: str,
    read: bool = True,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> None:
    await analytics.mark_read(ctx.workspace_id, message_id, read)


# ─── Reply drafts ────────────────────────────────────────────────────────────
# The negotiator's output. A draft is an `approvals` row of kind 'reply_draft'; approving
# it schedules the send through the same tick that sends sequence steps.


@router.get("/{workspace_id}/inbox/drafts")
async def list_reply_drafts(
    campaign_id: str | None = None,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await replies_repo.pending_drafts(ctx.workspace_id, campaign_id=campaign_id)


@router.get("/{workspace_id}/inbox/{message_id}/thread")
async def inbox_thread(
    message_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    """The whole conversation the reply sits in, including any reply the agent sent."""
    return await inbox_service.thread(ctx.workspace_id, message_id)


@router.post("/{workspace_id}/inbox/drafts/{approval_id}")
async def resolve_reply_draft(
    approval_id: str,
    body: ResolveReplyDraftRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Send the draft, edited or not, or throw it away. Approving queues it for the send tick."""
    return await inbox_service.resolve_draft(
        ctx.workspace_id,
        ctx.user.id,
        approval_id,
        approve=body.approve,
        subject=body.subject,
        body_html=body.body_html,
    )
