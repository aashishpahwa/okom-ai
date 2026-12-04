"""The lead table, server-side filtered and paged, and one lead's story."""

from __future__ import annotations

from typing import Any

from api.mcp.auth import current_actor
from api.mcp.tooling import okom_tool, page, workspace_for
from api.services import campaigns as campaigns_service
from core.errors import ValidationError
from core.repositories import leads as leads_repo
from core.repositories.agent_access import SCOPE_READ


@okom_tool(SCOPE_READ, title="Search leads", read_only=True, idempotent=True)
async def okom_search_leads(
    campaign_id: str,
    query: str = "",
    stage: str | None = None,
    sort: str = "created_at",
    order: str = "asc",
    limit: int = 25,
    offset: int = 0,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """One page of a campaign's leads. query matches company, name, email and any
    researched field; stage is one of the funnel stages returned in stage_counts
    (discovered, researched, contact_found, verified, qualified, approved, rejected,
    enrolled, replied, ...); sort is created_at, updated_at, external_key, email, stage or
    score. Each lead carries its researched fields under data and its sequence
    enrolments. Paging is server side; total is the filtered count.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    if sort not in leads_repo.SORTABLE_COLUMNS:
        raise ValidationError(f"sort must be one of {', '.join(leads_repo.SORTABLE_COLUMNS)}.")
    if order not in ("asc", "desc"):
        raise ValidationError("order must be asc or desc.")
    limit = max(1, min(limit, 100))
    result = await campaigns_service.leads_page(
        campaign_id,
        ctx.workspace_id,
        stage=stage,
        query=query,
        sort=sort,
        order=order,
        limit=limit,
        offset=max(0, offset),
    )
    out = page(result["leads"], total=result["filtered"], limit=limit, offset=offset)
    out["campaign_total"] = result["total"]
    out["stage_counts"] = result["stage_counts"]
    out["schema"] = result["schema"]
    return out


@okom_tool(SCOPE_READ, title="Lead detail", read_only=True, idempotent=True)
async def okom_get_lead(
    campaign_id: str, lead_id: str, workspace_id: str | None = None
) -> dict[str, Any]:
    """One lead with everything the campaign did to it: researched fields, enrolments,
    and a timeline of events and messages, newest first.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await campaigns_service.lead_detail(campaign_id, ctx.workspace_id, lead_id)
