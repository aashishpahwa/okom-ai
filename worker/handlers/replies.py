"""Reply processing: label an inbound email, act on the label, draft the answer.

One job per inbound message, queued by `replies.record_inbound` and by the catch-up sweep
in `ensure_replies_queued`. The job is idempotent: a message that already carries a label
or an escalation is skipped, so a retry after a crash cannot classify twice or draft
twice.

Order of operations, and why:

  escalation check   code, before any model call. Legal, refund or anger goes to a person.
  budget guard       the campaign's own cap, before the classifier spends a credit.
  classify           one metered call.
  act on the label   suppress, stop the enrolment, move the lead. Not undoable, so it
                     happens before the (retryable) drafting step, never after.
  budget guard       again; classification may have crossed the cap.
  draft              up to two metered calls.
  route              auto-send if the workspace opted in for this label and every check
                     passed; otherwise an approval a human resolves from the inbox.
"""

from __future__ import annotations

from typing import Any

import structlog

from core.agents.email_writer import Brand
from core.agents.negotiator import (
    TIMES_OFFERED_FOR,
    NegotiationRequest,
    classify_reply,
    detect_escalation,
    draft_reply,
    propose_meeting_slots,
)
from core.errors import BudgetExceeded, InsufficientCredits
from core.mail.dsn import parse_bounce
from core.providers.base import UsageContext
from core.providers.llm import LLMProvider
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import brands as brands_repo
from core.repositories import campaigns as campaigns_repo
from core.repositories import directory as directory_repo
from core.repositories import domains as domains_repo
from core.repositories import leads as leads_repo
from core.repositories import replies as replies_repo
from core.repositories import sequences as sequences_repo
from core.repositories import workspaces as workspaces_repo
from core.repositories.replies import NEGOTIABLE_LABELS, PROCESS_JOB
from worker.handlers.campaign import budget_guard

log = structlog.get_logger(__name__)

NODE_ID = "negotiator"

# Set in tests to run the handler against a fake vendor. None means `default_llm()`.
llm_override: LLMProvider | None = None


@handler(PROCESS_JOB)
async def process_reply(job: Job) -> dict[str, Any]:
    message_id = str(job.payload.get("message_id") or "")
    message = await replies_repo.get_message(message_id)

    if message["direction"] != "inbound":
        return {"skipped": "not inbound"}
    if message.get("reply_label") or message.get("reply_escalation"):
        return {
            "skipped": "already processed",
            "label": message.get("reply_label"),
            "escalation": message.get("reply_escalation"),
        }

    workspace_id = message["workspace_id"]
    campaign_id = message.get("campaign_id")
    workspace = await workspaces_repo.get(workspace_id)
    ctx = UsageContext(workspace_id=workspace_id, campaign_id=campaign_id, node_id=NODE_ID)
    thread = await replies_repo.thread(message)

    fresh_text = message.get("body_stripped") or message.get("body_html")
    escalation = detect_escalation(f"{message.get('subject') or ''}\n{fresh_text}")

    # The classifier is a metered call, so the campaign's own cap is checked before it,
    # not only before the draft. A capped campaign leaves the reply flagged for a person
    # rather than silently unlabeled.
    if not await _within_budget(campaign_id):
        await replies_repo.set_label(message_id, None, escalation="budget")
        await _note(message, "reply_escalated", {"reason": "budget"})
        return {"escalated": "budget"}

    try:
        classification = await classify_reply(ctx, reply=message, thread=thread, llm=llm_override)
    except InsufficientCredits:
        await replies_repo.set_label(message_id, None, escalation="credits")
        await _note(message, "reply_escalated", {"reason": "credits"})
        return {"escalated": "credits"}

    label = classification.label
    await replies_repo.set_label(message_id, label, escalation=escalation)
    await _apply_label(message, label, thread)
    await _note(
        message,
        "reply_classified",
        {"label": label, "reason": classification.reason, "escalation": escalation},
    )
    log.info(
        "reply.classified",
        message_id=message_id,
        label=label,
        escalation=escalation,
        credits=classification.credits,
    )

    if label not in NEGOTIABLE_LABELS:
        return {"label": label, "credits": classification.credits}
    if escalation:
        # Interested, but they also mentioned their lawyer. A person answers this one.
        return {"label": label, "escalated": escalation, "credits": classification.credits}
    if not campaign_id:
        # No outbound message matched, so there is no brief, no research and no thread to
        # negotiate from. Labeled, shown in the inbox, answered by a person.
        await replies_repo.set_label(message_id, label, escalation="unmatched")
        return {"label": label, "escalated": "unmatched", "credits": classification.credits}

    if not await _within_budget(campaign_id):
        await replies_repo.set_label(message_id, label, escalation="budget")
        await _note(message, "reply_escalated", {"reason": "budget"})
        return {"label": label, "escalated": "budget", "credits": classification.credits}

    lead = await _lead_values(message)
    campaign = await campaigns_repo.get(campaign_id) if campaign_id else {}
    brand_row = (
        await brands_repo.resolve_for_campaign(campaign_id)
        if campaign_id
        else await brands_repo.get_default(workspace_id)
    )
    mailbox = await _mailbox_for(message)
    sender_name = (mailbox or {}).get("display_name") or ""
    slots = propose_meeting_slots(workspace) if label in TIMES_OFFERED_FOR else []

    try:
        draft = await draft_reply(
            ctx,
            NegotiationRequest(
                label=label,
                reply=message,
                thread=thread,
                lead=lead,
                campaign_brief=str(campaign.get("goal_prompt") or ""),
                sender_name=sender_name,
                meeting_slots=slots,
            ),
            brand=Brand.from_row(brand_row),
            llm=llm_override,
        )
    except InsufficientCredits:
        await replies_repo.set_label(message_id, label, escalation="credits")
        await _note(message, "reply_escalated", {"reason": "credits"})
        return {"label": label, "escalated": "credits", "credits": classification.credits}

    in_reply_to = message.get("message_id") or _last_outbound_id(thread)
    payload = {
        "subject": draft.subject,
        "body_html": draft.body_html,
        "to_email": message["from_email"],
        "in_reply_to": in_reply_to,
        "thread_id": message.get("thread_id") or "",
        "mailbox_id": (mailbox or {}).get("id"),
        "enrollment_id": message.get("enrollment_id"),
        "lead_id": message.get("lead_id"),
        "meeting_slots": [slot.label() for slot in slots],
        "objection_answered": draft.objection_answered,
        "words": draft.words,
        "attempts": draft.attempts,
        "needs_review": draft.needs_review,
        "credits": classification.credits + draft.credits,
    }

    opted_in = label in list(workspace.get("reply_auto_send_labels") or [])
    if opted_in and not draft.needs_review:
        sent_id = await replies_repo.schedule_reply(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            enrollment_id=message.get("enrollment_id"),
            lead_id=message.get("lead_id"),
            mailbox_id=(mailbox or {}).get("id"),
            reply_to_message_id=message_id,
            to_email=message["from_email"],
            subject=draft.subject,
            body_html=draft.body_html,
            in_reply_to=in_reply_to,
            thread_id=message.get("thread_id") or "",
        )
        await _note(message, "reply_drafted", {"label": label, "auto_send": True})
        log.info("reply.auto_send_scheduled", message_id=message_id, outbound=sent_id)
        return {"label": label, "scheduled": sent_id, "credits": payload["credits"]}

    approval_id = await replies_repo.create_draft_approval(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        message_id=message_id,
        label=label,
        title=f"Reply to {message['from_email']}",
        instructions=(
            f"Needs a look before it goes out: {draft.needs_review}"
            if draft.needs_review
            else "Drafted from the lead's research, the brief and the thread. Edit or send."
        ),
        draft=payload,
    )
    await _note(message, "reply_drafted", {"label": label, "approval_id": approval_id})
    log.info("reply.draft_ready", message_id=message_id, approval_id=approval_id)
    return {"label": label, "approval_id": approval_id, "credits": payload["credits"]}


async def ensure_replies_queued() -> None:
    """Queue classification for inbound rows nothing has queued. Runs as an upkeep hook."""
    for row in await replies_repo.unqueued_inbound():
        await queue.enqueue(
            PROCESS_JOB,
            {"message_id": row["id"]},
            workspace_id=row["workspace_id"],
            priority=5,
            dedupe_key=replies_repo.process_dedupe_key(row["id"]),
        )


# ─── Helpers ─────────────────────────────────────────────────────────────────


async def _within_budget(campaign_id: str | None) -> bool:
    if not campaign_id:
        return True
    try:
        await budget_guard(campaign_id)
    except BudgetExceeded:
        return False
    return True


async def _apply_label(message: dict[str, Any], label: str, thread: list[dict[str, Any]]) -> None:
    """The consequences of a label, applied once.

    Unsubscribe and bounce add the address to the suppression list, which every future
    send checks, and end the enrolment. Any answer from a person ends the enrolment too:
    nobody should receive follow-up three after replying to follow-up two.
    """
    workspace_id = message["workspace_id"]
    enrollment_id = message.get("enrollment_id")
    lead_id = message.get("lead_id")
    address = await _lead_address(message, thread)

    if label == "unsubscribe":
        if address:
            await sequences_repo.suppress(
                workspace_id, email=address, reason="unsubscribed", note="Asked by reply"
            )
            # Honoured beyond this workspace: the directory never hands them out again.
            await directory_repo.opt_out(address, "unsubscribed_by_reply")
        if enrollment_id:
            await sequences_repo.finish(enrollment_id, "unsubscribed", "Asked to stop by reply")
        if lead_id:
            await leads_repo.set_stage([lead_id], "closed")
    elif label == "bounce":
        # The notice says which mailbox failed and, usually, why. A hard failure is the
        # answer a verification probe would have given, so it is recorded where the
        # verifier reads (`address_outcomes`) and written on the lead; a full inbox or a
        # policy refusal ends the enrolment without condemning the address.
        bounce = parse_bounce(str(message.get("body_html") or ""), expected_recipient=address)
        hard = bounce is not None and bounce.hard
        lead = (await leads_repo.get_many([lead_id]))[0] if lead_id else None
        if address:
            await sequences_repo.suppress(
                workspace_id, email=address, reason="bounced", note="Delivery failure notice"
            )
            if hard:
                await domains_repo.record_outcome(
                    address,
                    "bounced",
                    pattern=domains_repo.pattern_for(lead, address),
                    smtp_code=bounce.smtp_code if bounce is not None else 0,
                )
        if enrollment_id:
            await sequences_repo.finish(enrollment_id, "bounced", "Delivery failed")
        if lead_id:
            await leads_repo.merge_data(
                lead_id,
                {
                    "email_status": "invalid" if hard else "risky",
                    "email_verification_method": "delivery",
                    "email_verification_reason": (
                        bounce.reason if bounce is not None else "delivery_failed"
                    ),
                },
            )
            await leads_repo.set_stage([lead_id], "closed")
    elif label == "out_of_office":
        return
    else:
        # A person answered from the address: the strongest confirmation there is, and
        # one more sample for the domain's pattern.
        if address:
            lead = (await leads_repo.get_many([lead_id]))[0] if lead_id else None
            await domains_repo.record_outcome(
                address, "replied", pattern=domains_repo.pattern_for(lead, address)
            )
        if enrollment_id:
            await sequences_repo.finish(enrollment_id, "replied", f"Reply received ({label})")
        if lead_id:
            await leads_repo.set_stage([lead_id], "replied")


async def _lead_address(message: dict[str, Any], thread: list[dict[str, Any]]) -> str:
    """The address we were writing to. A bounce comes from the mail system, not the lead."""
    if message.get("lead_id"):
        leads = await leads_repo.get_many([message["lead_id"]])
        if leads and leads[0].get("email"):
            return str(leads[0]["email"])
    for item in reversed(thread):
        if item.get("direction") == "outbound" and item.get("to_email"):
            return str(item["to_email"])
    sender = str(message.get("from_email") or "")
    return "" if sender.lower().startswith(("mailer-daemon@", "postmaster@")) else sender


async def _lead_values(message: dict[str, Any]) -> dict[str, Any]:
    if not message.get("lead_id"):
        return {}
    leads = await leads_repo.get_many([message["lead_id"]])
    return leads_repo.flatten(leads[0]) if leads else {}


async def _mailbox_for(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("mailbox_id"):
        try:
            mailbox = await sequences_repo.get_mailbox(str(message["mailbox_id"]))
        except Exception:  # noqa: BLE001 - a deleted mailbox falls through to the default
            mailbox = None
        if mailbox and mailbox.get("status") == "active":
            return mailbox
    return await sequences_repo.default_mailbox(message["workspace_id"])


def _last_outbound_id(thread: list[dict[str, Any]]) -> str:
    for item in reversed(thread):
        if item.get("direction") == "outbound" and item.get("message_id"):
            return str(item["message_id"])
    return ""


async def _note(message: dict[str, Any], event: str, payload: dict[str, Any]) -> None:
    if message.get("lead_id"):
        await leads_repo.record_event(
            message["workspace_id"],
            message["lead_id"],
            event,
            node_id=NODE_ID,
            payload={"message_id": message["id"], **payload},
        )
