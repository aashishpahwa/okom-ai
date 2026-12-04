"""Campaign endpoints: design, inspect, run, review, and the lead table.

Thin by design. Anything beyond a repository call lives in api/services/campaigns.py, which
the MCP tools call too, so the Run button and `okom_run_campaign` cannot drift apart.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Awaitable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from api.deps import WorkspaceContext, get_workspace_context
from api.services import campaigns as campaigns_service
from api.services import sending as sending_service
from api.sse import Report, progress_stream
from core.nodes import registry
from core.providers.credentials import resolve as resolve_credentials
from core.repositories import campaigns as campaigns_repo
from core.repositories import leads as leads_repo

router = APIRouter(prefix="/workspaces/{workspace_id}/campaigns", tags=["campaigns"])


class CreateCampaignRequest(BaseModel):
    name: str = Field(default="Untitled campaign", max_length=140)
    goal_prompt: str = Field(default="", max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    # What the estimate assumes, and the ceiling discovery nodes aim for.
    expected_leads: int = Field(default=50, ge=1, le=1000)


class SaveBlueprintRequest(BaseModel):
    graph: dict[str, Any]
    note: str = ""


class ResolveApprovalRequest(BaseModel):
    lead_ids: list[str] = Field(default_factory=list)
    approve: bool = True


class SendDecisionRequest(BaseModel):
    # UUIDs, so a malformed id is a 422 here rather than a DataError deep in the UPDATE.
    approve: list[UUID] = Field(default_factory=list, max_length=5000)
    decline: list[UUID] = Field(default_factory=list, max_length=5000)


class UpdateCampaignRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=140)
    budget_credits: int | None = Field(default=None, ge=0)


# ─── Registry ────────────────────────────────────────────────────────────────


@router.get("/node-kinds")
async def node_kinds(_ctx: WorkspaceContext = Depends(get_workspace_context)) -> dict[str, Any]:
    """The node vocabulary, so the canvas can render any campaign without hardcoding kinds."""
    return {"kinds": registry.describe_all(await resolve_credentials(_ctx.workspace_id))}


# ─── Campaigns ───────────────────────────────────────────────────────────────


@router.get("")
async def list_campaigns(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> list[dict[str, Any]]:
    return await campaigns_repo.list_for_workspace(ctx.workspace_id)


@router.post("", status_code=201)
async def create_campaign(
    body: CreateCampaignRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    return await campaigns_repo.create(
        ctx.workspace_id, body.name, body.goal_prompt, created_by=ctx.user.id
    )


@router.get("/{campaign_id}")
async def get_campaign(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> dict[str, Any]:
    return await campaigns_service.detail(campaign_id, ctx.workspace_id)


# ─── The architect ───────────────────────────────────────────────────────────


@router.get("/{campaign_id}/chat")
async def get_chat(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> list[dict[str, Any]]:
    return await campaigns_service.chat_history(campaign_id, ctx.workspace_id)


@router.post("/{campaign_id}/chat", response_model=None)
async def chat(
    campaign_id: str,
    body: ChatRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any] | Response:
    """Talk to the architect. May return a blueprint, questions, or just a reply.

    Asked for `text/event-stream`, it streams what the architect is doing as `progress`
    events and then this same body as a `result` event (`api/sse.py`). Otherwise the body
    comes back as JSON once the design is done.
    """

    def work(report: Report | None = None) -> Awaitable[dict[str, Any]]:
        return campaigns_service.plan(
            campaign_id,
            ctx.workspace_id,
            ctx.user.id,
            message=body.message,
            expected_leads=body.expected_leads,
            on_progress=report,
        )

    if "text/event-stream" in request.headers.get("accept", ""):
        return await progress_stream(work)
    return await work()


@router.put("/{campaign_id}/blueprint")
async def save_blueprint(
    campaign_id: str,
    body: SaveBlueprintRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Save a user-edited blueprint as a new version."""
    return await campaigns_service.save_blueprint(
        campaign_id, ctx.workspace_id, ctx.user.id, graph=body.graph, note=body.note
    )


@router.get("/{campaign_id}/estimate")
async def estimate(
    campaign_id: str,
    expected_leads: int = Query(default=50, ge=1, le=1000),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    return await campaigns_service.estimate(
        campaign_id, ctx.workspace_id, expected_leads=expected_leads
    )


# ─── Running ─────────────────────────────────────────────────────────────────


@router.post("/{campaign_id}/run")
async def run_campaign(
    campaign_id: str,
    expected_leads: int = Query(default=50, ge=1, le=1000),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Start the campaign, refusing if the workspace cannot afford the projection."""
    return await campaigns_service.run(campaign_id, ctx.workspace_id, expected_leads=expected_leads)


@router.post("/{campaign_id}/pause")
async def pause_campaign(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> dict[str, Any]:
    return await campaigns_service.pause(campaign_id, ctx.workspace_id)


@router.post("/{campaign_id}/resume")
async def resume_campaign(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> dict[str, Any]:
    """Undo a pause by re-queueing the frontier of the paused run."""
    return await campaigns_service.resume(campaign_id, ctx.workspace_id)


@router.patch("/{campaign_id}")
async def update_campaign(
    campaign_id: str,
    body: UpdateCampaignRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Rename a campaign, or cap what it may spend."""
    return await campaigns_service.update(campaign_id, ctx.workspace_id, **body.model_dump())


@router.delete("/{campaign_id}", status_code=204)
async def delete_campaign(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> None:
    """Delete a campaign and everything under it. Refused while it is running."""
    await campaigns_service.delete(campaign_id, ctx.workspace_id)


# ─── Leads ───────────────────────────────────────────────────────────────────


@router.get("/{campaign_id}/leads")
async def list_leads(
    campaign_id: str,
    stage: str | None = None,
    q: str = "",
    sort: str = "created_at",
    order: str = "asc",
    limit: int = Query(default=50, le=500),
    offset: int = 0,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """One page of the lead table, with its filter applied server side.

    Filtering and sorting live here rather than in the browser because a campaign that
    worked is a campaign with thousands of leads, and shipping all of them to the client
    to slice locally stops working at exactly the point the customer starts succeeding.
    """
    return await campaigns_service.leads_page(
        campaign_id,
        ctx.workspace_id,
        stage=stage,
        query=q,
        sort=sort,
        order=order,
        limit=limit,
        offset=offset,
    )


@router.get("/{campaign_id}/leads-export")
async def export_leads(
    campaign_id: str,
    stage: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> Response:
    """The lead table as CSV.

    Every outreach operator eventually wants the list somewhere else -- a CRM, a
    spreadsheet, a colleague. A product that holds the data hostage gets worked around
    with a screenshot, so this is a plain download with no gate on it.

    Honours the same stage and search filter as the table, so the file matches the rows
    on screen: exporting "the 3 leads I searched for" used to download every lead.
    """
    campaign = await campaigns_service.owned(campaign_id, ctx.workspace_id)
    schema = await campaigns_repo.lead_schema(campaign_id)
    leads = await leads_repo.all_for_export(campaign_id, stage=stage, query=q)

    fields = [field["key"] for field in schema]
    # Fall back to whatever the rows actually carry, so a campaign whose schema was never
    # derived still exports its data rather than an empty grid of headers.
    if not fields:
        seen: dict[str, None] = {}
        for lead in leads:
            for key in lead.get("data") or {}:
                seen.setdefault(key, None)
        fields = list(seen)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["lead", "email", "stage", "created_at", *fields])
    for lead in leads:
        data = lead.get("data") or {}
        writer.writerow(
            [
                lead.get("external_key", ""),
                lead.get("email", ""),
                lead.get("stage", ""),
                lead.get("created_at", ""),
                *[_csv_cell(data.get(field)) for field in fields],
            ]
        )

    slug = re.sub(r"[^a-zA-Z0-9]+", "-", campaign.get("name") or "campaign").strip("-").lower()
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{slug or "campaign"}-leads.csv"'},
    )


@router.get("/{campaign_id}/leads/{lead_id}")
async def lead_detail(
    campaign_id: str,
    lead_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """One lead, with the full story of what the campaign did to it."""
    return await campaigns_service.lead_detail(campaign_id, ctx.workspace_id, lead_id)


@router.get("/{campaign_id}/stats")
async def campaign_stats(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> dict[str, Any]:
    """Funnel, deliverability and spend -- how a campaign is actually judged."""
    from core.repositories import analytics as analytics_repo

    await campaigns_service.owned(campaign_id, ctx.workspace_id)
    return await analytics_repo.campaign_stats(campaign_id)


@router.get("/{campaign_id}/activity")
async def campaign_activity(
    campaign_id: str,
    limit: int = Query(default=80, le=300),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """The latest run as a log: every call the agent made and every node transition."""
    return await campaigns_service.activity(campaign_id, ctx.workspace_id, limit=limit)


@router.get("/{campaign_id}/dropped")
async def campaign_dropped(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> dict[str, Any]:
    """What the latest run let go at each step, with the reason and a few names."""
    return await campaigns_service.dropped_summary(campaign_id, ctx.workspace_id)


@router.get("/{campaign_id}/sequences")
async def campaign_sequences(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> list[dict[str, Any]]:
    """The follow-up sequences this campaign enrols into, with per-step send counts.

    The blueprint says a sequence has three steps; this says step two has gone to 180
    people and pulled four replies. Only the second one tells you whether it works.
    """
    await campaigns_service.owned(campaign_id, ctx.workspace_id)
    return await campaigns_repo.sequences_with_stats(campaign_id)


@router.get("/{campaign_id}/nodes/{node_id}/leads")
async def node_leads(
    campaign_id: str,
    node_id: str,
    limit: int = Query(default=200, le=500),
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """What went into a node, what came out, and what it dropped."""
    return await campaigns_service.node_leads(campaign_id, ctx.workspace_id, node_id, limit=limit)


@router.get("/{campaign_id}/preview-email")
async def preview_email(
    campaign_id: str,
    lead_id: str | None = None,
    step: int = 1,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Draft the email a lead would actually receive, without sending it. Costs credits."""
    return await campaigns_service.preview_email(
        campaign_id, ctx.workspace_id, lead_id=lead_id, step=step
    )


@router.get("/{campaign_id}/sending")
async def sending_status(
    campaign_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    return await sending_service.status(campaign_id, ctx.workspace_id)


@router.post("/{campaign_id}/sending/start")
async def start_sending(
    campaign_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Arm every held enrolment. The one irreversible action in the product."""
    return await sending_service.start(campaign_id, ctx.workspace_id)


@router.get("/{campaign_id}/sending/review")
async def sending_review(
    campaign_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Everyone a finished run is holding, for a person to approve or decline one by one."""
    return await sending_service.review(campaign_id, ctx.workspace_id)


@router.post("/{campaign_id}/sending/decide")
async def decide_sending(
    campaign_id: str,
    body: SendDecisionRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, int]:
    """Start sending to the approved and drop the declined. Irreversible for the approved."""
    return await sending_service.decide(
        campaign_id,
        ctx.workspace_id,
        approve=[str(lead_id) for lead_id in body.approve],
        decline=[str(lead_id) for lead_id in body.decline],
        user_id=ctx.user.id,
    )


@router.post("/{campaign_id}/sending/restart")
async def restart_sending(
    campaign_id: str,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, int]:
    """Explicitly send a wholly completed sequence again from its first step."""
    return await sending_service.restart(campaign_id, ctx.workspace_id)


# ─── Approvals ───────────────────────────────────────────────────────────────


@router.get("/{campaign_id}/approvals")
async def list_approvals(
    campaign_id: str, ctx: WorkspaceContext = Depends(get_workspace_context)
) -> list[dict[str, Any]]:
    return await campaigns_service.list_approvals(campaign_id, ctx.workspace_id)


@router.post("/{campaign_id}/approvals/{approval_id}")
async def resolve_approval(
    campaign_id: str,
    approval_id: str,
    body: ResolveApprovalRequest,
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> dict[str, Any]:
    """Record the user's selection and resume the branch that was waiting on it."""
    return await campaigns_service.resolve_approval(
        campaign_id,
        ctx.workspace_id,
        ctx.user.id,
        approval_id,
        lead_ids=body.lead_ids,
        approve=body.approve,
    )


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _csv_cell(value: Any) -> str:
    """A jsonb value as one spreadsheet cell.

    Lists and dicts become JSON rather than Python reprs, so a column of tags opens as
    ["a","b"] in Excel instead of ['a', 'b'].
    """
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)
