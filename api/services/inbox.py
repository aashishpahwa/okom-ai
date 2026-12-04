"""Inbox use cases: reading a thread and resolving the negotiator's drafts."""

from __future__ import annotations

from typing import Any

from core.agents.negotiator import normalise_ranges
from core.agents.prompts import humanize_html, humanize_subject
from core.errors import Conflict, NotFound, ValidationError
from core.repositories import replies as replies_repo


async def thread(workspace_id: str, message_id: str) -> list[dict[str, Any]]:
    """The whole conversation the reply sits in, including any reply the agent sent."""
    message = await replies_repo.get_message(message_id)
    if message["workspace_id"] != workspace_id:
        raise NotFound("Message not found in this workspace.")
    return [
        {
            "id": item["id"],
            "direction": item["direction"],
            "status": item["status"],
            "subject": item["subject"],
            "body_html": item["body_html"],
            "from_email": item["from_email"],
            "to_email": item["to_email"],
            "reply_label": item.get("reply_label"),
            "sent_at": item.get("sent_at"),
            "scheduled_at": item.get("scheduled_at"),
            "created_at": item["created_at"],
        }
        for item in await replies_repo.thread(message)
    ]


async def resolve_draft(
    workspace_id: str,
    user_id: str,
    approval_id: str,
    *,
    approve: bool,
    subject: str | None = None,
    body_html: str | None = None,
) -> dict[str, Any]:
    """Send the draft, edited or not, or throw it away.

    Approving does not send: it queues the reply for the send tick, so the mailbox's daily
    cap, the sending window and the suppression list all still apply. Edits pass through
    the same cleanup as the agent's own text, so a pasted em dash does not slip out.
    """
    draft = await replies_repo.get_draft(workspace_id, approval_id)
    if draft["status"] != "pending":
        raise Conflict("This draft has already been resolved.")
    payload = dict(draft.get("payload") or {})

    if not approve:
        await replies_repo.resolve_draft(approval_id, approved=False, resolved_by=user_id)
        return {"status": "rejected"}

    clean_subject = humanize_subject(subject or str(payload.get("subject") or "")).strip()
    clean_body = normalise_ranges(humanize_html(body_html or str(payload.get("body_html") or "")))
    if not clean_subject or not clean_body.strip():
        raise ValidationError("A reply needs a subject and a body.")

    inbound = await replies_repo.get_message(str(payload.get("message_id") or ""))
    sent_id = await replies_repo.schedule_reply(
        workspace_id=workspace_id,
        campaign_id=draft.get("campaign_id"),
        enrollment_id=inbound.get("enrollment_id"),
        lead_id=inbound.get("lead_id"),
        mailbox_id=payload.get("mailbox_id") or inbound.get("mailbox_id"),
        reply_to_message_id=inbound["id"],
        to_email=str(payload.get("to_email") or inbound["from_email"]),
        subject=clean_subject,
        body_html=clean_body,
        in_reply_to=str(payload.get("in_reply_to") or inbound.get("message_id") or ""),
        thread_id=str(payload.get("thread_id") or inbound.get("thread_id") or ""),
    )
    await replies_repo.resolve_draft(
        approval_id, approved=True, resolved_by=user_id, sent_message_id=sent_id
    )
    return {"status": "scheduled", "message_id": sent_id}
