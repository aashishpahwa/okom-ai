"""Sending use cases: the one irreversible step, its preview, and the review before it."""

from __future__ import annotations

from typing import Any

from api.services.campaigns import owned
from core.errors import Conflict, ValidationError
from core.repositories import leads as leads_repo
from core.repositories import sequences as sequences_repo
from core.repositories import workspaces as workspaces_repo


async def status(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    await owned(campaign_id, workspace_id)
    counts = await sequences_repo.enrollment_counts(campaign_id)
    mailbox = await sequences_repo.default_mailbox(workspace_id)
    return {**counts, "has_mailbox": mailbox is not None}


async def review(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    """Who a finished run would email, and what happens to each one once approved.

    A run ends with everyone it found held, and it used to end there in silence: the
    campaign said "completed", and the only way on was a button inside the email preview
    that emailed everyone at once. This is the list a person decides on, one by one.
    """
    await owned(campaign_id, workspace_id)
    mailbox = await sequences_repo.default_mailbox(workspace_id)
    workspace = await workspaces_repo.get(workspace_id)
    return {
        "people": await sequences_repo.held_for_review(campaign_id),
        "steps": await sequences_repo.steps_by_node(campaign_id),
        "mailbox": (
            {"email": mailbox.get("email"), "display_name": mailbox.get("display_name") or ""}
            if mailbox
            else None
        ),
        "window": {
            "timezone": workspace.get("timezone"),
            "start_hour": workspace.get("send_window_start"),
            "end_hour": workspace.get("send_window_end"),
            "weekends": workspace.get("send_on_weekends"),
        },
    }


async def decide(
    campaign_id: str,
    workspace_id: str,
    *,
    approve: list[str],
    decline: list[str],
    user_id: str | None = None,
) -> dict[str, int]:
    """Send to the people approved, and take the declined out for good.

    Only people still held are touched, so a stale screen or a crafted request cannot
    re-arm someone declined, reach another campaign's leads, or start a sequence twice.
    Approving needs a mailbox, as starting always has; declining sends nothing and does not.
    """
    await owned(campaign_id, workspace_id)
    if set(approve) & set(decline):
        raise ValidationError("A person cannot be both approved and declined.")
    if approve and await sequences_repo.default_mailbox(workspace_id) is None:
        raise Conflict("Connect a mailbox in Settings before approving anyone.")

    declined = await sequences_repo.decline_held(campaign_id, decline)
    released = await sequences_repo.release_held(campaign_id, approve) if approve else []

    await leads_repo.set_stage(declined, "rejected")
    by = {"by": user_id} if user_id else {}
    await leads_repo.record_events(workspace_id, declined, "send_declined", payload=by)
    await leads_repo.record_events(workspace_id, released, "send_approved", payload=by)
    return {"released": len(released), "declined": len(declined)}


async def start(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    """Arm every held enrolment. The one irreversible action in the product.

    Refuses without a connected mailbox rather than arming enrolments that would fail on
    their first attempt and mark themselves failed.
    """
    await owned(campaign_id, workspace_id)
    if await sequences_repo.default_mailbox(workspace_id) is None:
        raise Conflict("Connect a mailbox in Settings before starting to send.")
    released = await sequences_repo.release_paused(campaign_id)
    return {"released": released}


async def restart(campaign_id: str, workspace_id: str) -> dict[str, int]:
    """Explicitly send a wholly completed sequence again from its first step."""
    await owned(campaign_id, workspace_id)
    if await sequences_repo.default_mailbox(workspace_id) is None:
        raise Conflict("Connect a mailbox in Settings before sending this sequence again.")
    restarted = await sequences_repo.restart_completed(campaign_id)
    if restarted == 0:
        raise Conflict("Only a sequence whose enrolments are all completed can be sent again.")
    return {"restarted": restarted}
