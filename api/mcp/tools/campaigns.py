"""Campaigns: create, plan with the architect, run, inspect, review."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from mcp.server.mcpserver import Context

from api.mcp.auth import current_actor
from api.mcp.tooling import okom_tool, page, workspace_for
from api.services import campaigns as campaigns_service
from core.errors import ValidationError
from core.repositories import analytics
from core.repositories import campaigns as campaigns_repo
from core.repositories.agent_access import SCOPE_READ, SCOPE_WRITE

CAMPAIGN_FIELDS = (
    "id",
    "name",
    "status",
    "goal_prompt",
    "budget_credits",
    "spent_credits",
    "active_blueprint_id",
    "created_at",
    "updated_at",
)


def _campaign_view(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in CAMPAIGN_FIELDS if key in row}


@okom_tool(SCOPE_READ, title="List campaigns", read_only=True, idempotent=True)
async def okom_list_campaigns(
    workspace_id: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    """Every campaign in the workspace with its status (draft, ready, running, paused,
    completed, failed), budget and spend. Use okom_get_campaign for the design and the
    run state of one of them.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    rows = await campaigns_repo.list_for_workspace(ctx.workspace_id)
    limit = max(1, min(limit, 200))
    items = [_campaign_view(row) for row in rows[offset : offset + limit]]
    return page(items, total=len(rows), limit=limit, offset=offset)


@okom_tool(SCOPE_READ, title="Campaign detail", read_only=True, idempotent=True)
async def okom_get_campaign(campaign_id: str, workspace_id: str | None = None) -> dict[str, Any]:
    """One campaign in full: the active blueprint (the graph of nodes the architect or a
    person designed), the latest run and the state of every node in it, the lead schema,
    the lead count, and the budget. The blueprint's nodes have an id, a kind, a config,
    and inputs naming their parents.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await campaigns_service.detail(campaign_id, ctx.workspace_id)


@okom_tool(SCOPE_WRITE, title="Create campaign")
async def okom_create_campaign(
    name: str = "Untitled campaign", goal_prompt: str = "", workspace_id: str | None = None
) -> dict[str, Any]:
    """Create an empty campaign. goal_prompt is the brief in the person's words (who to
    reach, what to say, what outcome). Follow up with okom_plan_campaign to design it;
    nothing runs and nothing is spent until okom_run_campaign.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    if len(name) > 140 or len(goal_prompt) > 4000:
        raise ValidationError("name is limited to 140 characters and goal_prompt to 4000.")
    row = await campaigns_repo.create(ctx.workspace_id, name, goal_prompt, created_by=ctx.user.id)
    return _campaign_view(row)


@okom_tool(SCOPE_WRITE, title="Plan a campaign with the architect", open_world=True)
async def okom_plan_campaign(
    campaign_id: str,
    message: str,
    ctx: Context,
    expected_leads: int = 50,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Talk to Okom's campaign architect. Send the brief (or an answer to its questions)
    and it replies with either questions, or a proposed blueprint saved as a new version
    together with a credit estimate for expected_leads leads. Spends up to 30 credits per
    turn. Can take a minute. Show the person the estimate and the plan and ask before
    calling okom_run_campaign; the architect does not run anything itself.
    """
    if not 1 <= len(message) <= 4000:
        raise ValidationError("message must be 1 to 4000 characters.")
    if not 1 <= expected_leads <= 1000:
        raise ValidationError("expected_leads must be from 1 to 1000.")
    wctx = await workspace_for(current_actor(), workspace_id)

    # The architect is one call of up to eight model turns. Each step it reports goes to the
    # client as it happens, and the latest one again every ten seconds, which keeps the
    # client's tool timeout from firing while a model call is slow.
    sent = 0
    latest = "Reading the brief"

    async def notify(text: str) -> None:
        nonlocal sent
        sent += 1
        # A client that ignores progress is fine; one that closed the stream is too.
        with contextlib.suppress(Exception):
            await ctx.report_progress(sent, None, text)

    async def relay(event: dict[str, Any]) -> None:
        nonlocal latest
        latest = str(event.get("message") or latest)
        await notify(latest)

    work = asyncio.create_task(
        campaigns_service.plan(
            campaign_id,
            wctx.workspace_id,
            wctx.user.id,
            message=message,
            expected_leads=expected_leads,
            on_progress=relay,
        )
    )
    while True:
        done, _ = await asyncio.wait({work}, timeout=10)
        if done:
            break
        await notify(latest)
    result = work.result()
    blueprint = result.get("blueprint")
    return {
        "reply": result["reply"],
        "questions": result["questions"],
        "blueprint_id": blueprint["id"] if blueprint else None,
        "blueprint_version": blueprint.get("version") if blueprint else None,
        "graph": result["graph"],
        "estimate": result["estimate"],
        "credits_spent": result["credits_spent"],
    }


@okom_tool(SCOPE_READ, title="Architect conversation", read_only=True, idempotent=True)
async def okom_get_campaign_chat(
    campaign_id: str, workspace_id: str | None = None
) -> dict[str, Any]:
    """The conversation so far between the person (or you) and the architect for this
    campaign, oldest first, with the blueprint version each turn produced.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    rows = await campaigns_service.chat_history(campaign_id, ctx.workspace_id)
    return {"items": rows, "count": len(rows)}


@okom_tool(SCOPE_WRITE, title="Save a blueprint")
async def okom_save_blueprint(
    campaign_id: str,
    graph: dict[str, Any],
    note: str = "",
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Save a blueprint you authored or edited as a new version and make it active. The
    graph is {"nodes": [{"id", "kind", "config", "inputs": [parent ids]}], "notes"}; see
    okom_list_node_kinds for the kinds and their config schemas. The server validates the
    graph and rejects it with a reason if a kind, a config or an edge is wrong. Prefer
    okom_plan_campaign unless the change is small and specific.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    row = await campaigns_service.save_blueprint(
        campaign_id, ctx.workspace_id, ctx.user.id, graph=graph, note=note
    )
    return {
        "blueprint_id": row["id"],
        "version": row.get("version"),
        "estimated_credits": row.get("estimated_credits"),
    }


@okom_tool(SCOPE_READ, title="Estimate a campaign", read_only=True, idempotent=True)
async def okom_estimate_campaign(
    campaign_id: str, expected_leads: int = 50, workspace_id: str | None = None
) -> dict[str, Any]:
    """What running the active blueprint would cost for expected_leads leads, per node
    and in total, against the current balance. Deliberately pessimistic: it assumes every
    lead reaches every node.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    if not 1 <= expected_leads <= 1000:
        raise ValidationError("expected_leads must be from 1 to 1000.")
    return await campaigns_service.estimate(
        campaign_id, ctx.workspace_id, expected_leads=expected_leads
    )


@okom_tool(SCOPE_WRITE, title="Run a campaign")
async def okom_run_campaign(
    campaign_id: str, expected_leads: int = 50, workspace_id: str | None = None
) -> dict[str, Any]:
    """Start the active blueprint: discovery, research, contact finding, verification and
    qualification run in the background and spend credits as they go. Refused if the
    workspace cannot afford the estimate. Sends no email: enrolments are held until
    okom_start_sending. Ask the person before calling this.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    if not 1 <= expected_leads <= 1000:
        raise ValidationError("expected_leads must be from 1 to 1000.")
    return await campaigns_service.run(campaign_id, ctx.workspace_id, expected_leads=expected_leads)


@okom_tool(SCOPE_WRITE, title="Pause a campaign", idempotent=True)
async def okom_pause_campaign(campaign_id: str, workspace_id: str | None = None) -> dict[str, Any]:
    """Pause a running campaign. Nodes already in flight finish; nothing new starts."""
    ctx = await workspace_for(current_actor(), workspace_id)
    return _campaign_view(await campaigns_service.pause(campaign_id, ctx.workspace_id))


@okom_tool(SCOPE_WRITE, title="Resume a campaign", idempotent=True)
async def okom_resume_campaign(campaign_id: str, workspace_id: str | None = None) -> dict[str, Any]:
    """Resume a paused or failed campaign from where it stopped, without re-running or
    re-paying for nodes that already finished.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    result = await campaigns_service.resume(campaign_id, ctx.workspace_id)
    return {
        "campaign": _campaign_view(result["campaign"]),
        "run": result["run"],
        "restarted_nodes": result["restarted"],
    }


@okom_tool(SCOPE_WRITE, title="Rename or cap a campaign", idempotent=True)
async def okom_update_campaign(
    campaign_id: str,
    name: str | None = None,
    budget_credits: int | None = None,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Rename a campaign, or set the most credits it may spend (0 removes the cap)."""
    ctx = await workspace_for(current_actor(), workspace_id)
    if budget_credits is not None and budget_credits < 0:
        raise ValidationError("budget_credits cannot be negative.")
    row = await campaigns_service.update(
        campaign_id, ctx.workspace_id, name=name, budget_credits=budget_credits
    )
    return _campaign_view(row)


@okom_tool(SCOPE_WRITE, title="Delete a campaign", destructive=True)
async def okom_delete_campaign(
    campaign_id: str, confirm: bool = False, workspace_id: str | None = None
) -> dict[str, Any]:
    """Delete a campaign and everything under it: leads, runs, messages. Cannot be
    undone and is refused while the campaign is running. Without confirm=true it only
    reports what would be deleted; confirm with the person first.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    campaign = await campaigns_service.owned(campaign_id, ctx.workspace_id)
    lead_count = await campaigns_repo.stage_counts(campaign_id)
    if not confirm:
        return {
            "would_delete": _campaign_view(campaign),
            "leads": sum(lead_count.values()),
            "confirm": "Call again with confirm=true to delete.",
        }
    await campaigns_service.delete(campaign_id, ctx.workspace_id)
    return {"deleted": campaign_id, "leads": sum(lead_count.values())}


@okom_tool(SCOPE_READ, title="Campaign stats", read_only=True, idempotent=True)
async def okom_get_campaign_stats(
    campaign_id: str, workspace_id: str | None = None
) -> dict[str, Any]:
    """Funnel by stage, deliverability (sent, delivered, bounced, replied), reply rate
    and credits spent for one campaign. How a campaign is actually judged.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    await campaigns_service.owned(campaign_id, ctx.workspace_id)
    return await analytics.campaign_stats(campaign_id)


@okom_tool(SCOPE_READ, title="Run log", read_only=True, idempotent=True)
async def okom_get_campaign_activity(
    campaign_id: str, limit: int = 80, workspace_id: str | None = None
) -> dict[str, Any]:
    """What the agent did on the latest run, newest first: every web search, page read,
    model call and lookup with what it was about and what it cost, plus every node
    starting, finishing or stopping for a person. Use it to watch a run as it happens or
    to explain where the credits went.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await campaigns_service.activity(
        campaign_id, ctx.workspace_id, limit=max(1, min(limit, 300))
    )


@okom_tool(SCOPE_READ, title="Sequences", read_only=True, idempotent=True)
async def okom_list_sequences(campaign_id: str, workspace_id: str | None = None) -> dict[str, Any]:
    """The follow-up sequences the campaign enrols leads into, with per-step counts of
    sends and replies. The blueprint says a sequence has three steps; this says how each
    step is doing.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    await campaigns_service.owned(campaign_id, ctx.workspace_id)
    rows = await campaigns_repo.sequences_with_stats(campaign_id)
    return {"items": rows, "count": len(rows)}


@okom_tool(SCOPE_READ, title="Leads through a node", read_only=True, idempotent=True)
async def okom_get_node_leads(
    campaign_id: str, node_id: str, limit: int = 50, workspace_id: str | None = None
) -> dict[str, Any]:
    """Audit one node of the latest run: which leads went in, which came out, which it
    dropped, and its stats and error. This is how to answer "why did the filter drop
    these seven" or "what is the researcher doing right now".
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    limit = max(1, min(limit, 200))
    return await campaigns_service.node_leads(campaign_id, ctx.workspace_id, node_id, limit=limit)


@okom_tool(SCOPE_WRITE, title="Preview an email", open_world=True)
async def okom_preview_email(
    campaign_id: str,
    lead_id: str | None = None,
    step: int = 1,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Draft the real email one lead would receive at a given sequence step, using the
    same writer and brand profile the send loop uses. Omit lead_id for a random enrolled
    lead. Spends credits, because it is a real generation. Nothing is sent.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await campaigns_service.preview_email(
        campaign_id, ctx.workspace_id, lead_id=lead_id, step=step
    )


# ─── Approvals ───────────────────────────────────────────────────────────────


@okom_tool(SCOPE_READ, title="Pending approvals", read_only=True, idempotent=True)
async def okom_list_approvals(campaign_id: str, workspace_id: str | None = None) -> dict[str, Any]:
    """Lead selections waiting for a human: each has the node that stopped, its
    instructions, and the leads it offered. The run stays parked until one is resolved.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    rows = await campaigns_service.list_approvals(campaign_id, ctx.workspace_id)
    return {"items": rows, "count": len(rows)}


@okom_tool(SCOPE_WRITE, title="Resolve an approval")
async def okom_resolve_approval(
    campaign_id: str,
    approval_id: str,
    lead_ids: list[str] | None = None,
    approve: bool = True,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Approve a subset of the offered leads (lead_ids) and let the run continue with
    them, or reject the whole selection with approve=false. Only ids the approval
    offered are accepted. Show the person the list before approving on their behalf.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await campaigns_service.resolve_approval(
        campaign_id,
        ctx.workspace_id,
        ctx.user.id,
        approval_id,
        lead_ids=lead_ids or [],
        approve=approve,
    )
