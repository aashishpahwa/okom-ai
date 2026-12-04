"""Sending: the one irreversible step, always previewed first."""

from __future__ import annotations

from typing import Any

from api.mcp.auth import current_actor
from api.mcp.tooling import okom_tool, workspace_for
from api.services import sending as sending_service
from core.repositories import sequences as sequences_repo
from core.repositories.agent_access import SCOPE_READ, SCOPE_SEND


@okom_tool(SCOPE_READ, title="Sending status", read_only=True, idempotent=True)
async def okom_get_sending_status(
    campaign_id: str, workspace_id: str | None = None
) -> dict[str, Any]:
    """Enrolment counts for a campaign's sequences: total, paused (held, waiting for
    okom_start_sending), active, completed, replied, bounced, unsubscribed; and whether a
    mailbox is connected.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await sending_service.status(campaign_id, ctx.workspace_id)


@okom_tool(SCOPE_SEND, title="Start sending", open_world=True)
async def okom_start_sending(
    campaign_id: str, confirm: bool = False, workspace_id: str | None = None
) -> dict[str, Any]:
    """Arm every held enrolment so the scheduler starts sending inside the mailbox's
    daily cap, warm-up ramp and sending window. The one irreversible action in the
    product. Without confirm=true it returns the preview (how many would start, from
    which mailbox, under which window) and arms nothing. Show the person that preview and
    get an explicit yes before calling again with confirm=true.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    preview = await _preview(campaign_id, ctx.workspace_id)
    if not confirm:
        return {**preview, "confirm": "Call again with confirm=true to start sending."}
    result = await sending_service.start(campaign_id, ctx.workspace_id)
    return {**preview, "released": result["released"]}


@okom_tool(SCOPE_SEND, title="Send a completed sequence again", open_world=True)
async def okom_restart_sequence(
    campaign_id: str, confirm: bool = False, workspace_id: str | None = None
) -> dict[str, Any]:
    """Send a wholly completed sequence again from step one to everyone who finished it
    without replying, bouncing or unsubscribing. Without confirm=true it only reports
    how many would be restarted. Get an explicit yes first.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    preview = await _preview(campaign_id, ctx.workspace_id)
    if not confirm:
        return {
            **preview,
            "would_restart": preview["counts"].get("completed", 0),
            "confirm": "Call again with confirm=true to send again.",
        }
    result = await sending_service.restart(campaign_id, ctx.workspace_id)
    return {**preview, "restarted": result["restarted"]}


async def _preview(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    counts = await sending_service.status(campaign_id, workspace_id)
    mailbox = await sequences_repo.default_mailbox(workspace_id)
    from core.repositories import workspaces

    ws = await workspaces.get(workspace_id)
    return {
        "counts": {k: v for k, v in counts.items() if k != "has_mailbox"},
        "mailbox": (
            {
                "email": mailbox.get("email"),
                "daily_cap": mailbox.get("daily_cap"),
                "sent_today": mailbox.get("sent_today"),
                "status": mailbox.get("status"),
            }
            if mailbox
            else None
        ),
        "window": {
            "timezone": ws.get("timezone"),
            "start_hour": ws.get("send_window_start"),
            "end_hour": ws.get("send_window_end"),
            "weekends": ws.get("send_on_weekends"),
        },
    }
