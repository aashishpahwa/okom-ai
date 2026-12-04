"""The send scheduler.

Runs on a tick rather than one job per email. Each tick claims the enrolments whose next
step is due and tries to send them, subject to every guard that stands between a campaign
and a damaged sending reputation:

  suppression -> sending window -> mailbox daily cap -> jitter -> send

A blocked enrolment is rescheduled rather than dropped, so a campaign that hits its cap at
noon simply continues tomorrow.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import structlog

from core import db
from core.agents.copy_checks import plain_text
from core.agents.email_writer import Brand, DraftRequest, draft_email
from core.errors import InsufficientCredits, ProviderError, RecipientRefused
from core.mail import smtp, window
from core.mail.dsn import parse_bounce
from core.providers.base import UsageContext
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import brands as brands_repo
from core.repositories import domains as domains_repo
from core.repositories import leads as leads_repo
from core.repositories import replies as replies_repo
from core.repositories import sequences as sequences_repo

log = structlog.get_logger(__name__)

TICK = "sending.tick"
BATCH = 25
TICK_INTERVAL_SECONDS = 60


@handler(TICK)
async def sending_tick(job: Job) -> dict[str, object]:
    """Process due enrolments, then schedule the next tick."""
    claimed = await sequences_repo.claim_due_enrollments(limit=BATCH)

    sent = 0
    skipped = 0
    for enrollment in claimed:
        try:
            if await _process(enrollment):
                sent += 1
            else:
                skipped += 1
        except InsufficientCredits:
            # Stop the enrolment rather than retrying into an empty balance every minute.
            await sequences_repo.finish(enrollment["id"], "paused", "Out of credits")
            skipped += 1
        except ProviderError as exc:
            log.warning("sending.failed", enrollment=enrollment["id"], error=str(exc))
            if exc.retryable:
                await sequences_repo.reschedule(enrollment["id"], minutes=30)
            else:
                await sequences_repo.finish(enrollment["id"], "failed", str(exc))
            skipped += 1
        except Exception as exc:  # noqa: BLE001 - one enrolment must not stop the batch
            # A bug or a bad row on one enrolment used to abort the whole tick, leaving
            # the rest of the claimed batch unsent until upkeep noticed. Park it and
            # carry on; the error is on the enrolment for the operator to see.
            log.error("sending.crashed", enrollment=enrollment["id"], error=str(exc))
            await sequences_repo.finish(enrollment["id"], "failed", f"Unexpected error: {exc}")
            skipped += 1

    # Agent-drafted replies ride the same tick and the same guards. They are claimed from
    # `messages` rather than `enrollments` because a reply is not a sequence step: the
    # enrolment that produced it has already ended with 'replied'.
    replies_sent = 0
    for reply in await replies_repo.claim_due_replies(limit=BATCH):
        try:
            if await _process_reply(reply):
                replies_sent += 1
            else:
                skipped += 1
        except ProviderError as exc:
            # _process_reply has already recorded the failure and either deferred the
            # row or marked it terminal; nothing more to schedule here.
            log.warning("sending.reply_failed", message=reply["id"], error=str(exc))
            skipped += 1

    # Self-rescheduling: one tick always queues the next, so the loop survives restarts
    # without a separate cron.
    #
    # The dedupe key is bucketed by the minute the next tick is due, not a constant. A
    # constant collides with the tick currently running -- which still holds the key,
    # because it is not 'completed' until this handler returns -- so the enqueue would be
    # swallowed and the loop would stop dead after exactly one tick, silently never
    # sending another email.
    await _schedule_next_tick(TICK_INTERVAL_SECONDS)

    return {
        "claimed": len(claimed),
        "sent": sent,
        "replies_sent": replies_sent,
        "skipped": skipped,
    }


async def _process_reply(reply: dict) -> bool:
    """Send one drafted reply. False when it was deferred or stopped.

    The same gauntlet as a sequence step, in the same order: suppression, mailbox, window,
    daily cap, jitter, SMTP. The difference is what a block does: the row's `scheduled_at`
    moves instead of an enrolment's `next_run_at`.
    """
    workspace_id = reply["workspace_id"]
    to_email = str(reply.get("to_email") or "").strip()
    if not to_email:
        await replies_repo.mark_reply_failed(reply["id"], "No recipient address", terminal=True)
        return False

    # Approved an hour ago, unsubscribed since. The list wins.
    if await sequences_repo.is_suppressed(workspace_id, to_email):
        await replies_repo.mark_reply_failed(reply["id"], "Address is suppressed", terminal=True)
        return False

    mailbox = await _resolve_mailbox(workspace_id, {"mailbox_id": reply.get("mailbox_id")})
    if mailbox is None:
        await replies_repo.defer_reply(
            reply["id"], minutes=60, reason=sequences_repo.MAILBOX_UNAVAILABLE
        )
        return False

    workspace = await db.fetchrow("SELECT * FROM workspaces WHERE id = $1", workspace_id)
    if not _inside_send_window(workspace):
        await replies_repo.defer_reply(
            reply["id"],
            minutes=_minutes_to_window(workspace),
            reason=sequences_repo.OUTSIDE_SEND_WINDOW,
        )
        return False

    if not await sequences_repo.claim_send_slot(mailbox["id"]):
        await replies_repo.defer_reply(
            reply["id"],
            minutes=_minutes_until_cap_resets(workspace),
            reason=sequences_repo.DAILY_CAP_REACHED,
        )
        return False

    try:
        credentials = await sequences_repo.smtp_credentials(mailbox["id"])
        outgoing = smtp.OutgoingEmail(
            to_email=to_email,
            subject=reply["subject"],
            body_html=reply["body_html"],
            from_email=credentials["email"],
            from_name=credentials["display_name"],
            in_reply_to=reply.get("in_reply_to") or "",
            references=await _references_for(reply),
        )
        await _jitter()
    except Exception:
        await sequences_repo.release_send_slot(mailbox["id"])
        raise

    try:
        result = await smtp.send(credentials, outgoing)
    except RecipientRefused as exc:
        # The address, not the mailbox: record it against the lead and stop this thread.
        await replies_repo.mark_reply_failed(reply["id"], str(exc), terminal=True)
        await _recipient_refused(
            exc,
            workspace_id=workspace_id,
            to_email=to_email,
            lead_id=str(reply.get("lead_id") or ""),
            enrollment_id=str(reply.get("enrollment_id") or ""),
        )
        return False
    except ProviderError as exc:
        await replies_repo.mark_reply_failed(reply["id"], str(exc), terminal=not exc.retryable)
        if not exc.retryable:
            await sequences_repo.set_mailbox_status(mailbox["id"], "error", str(exc))
        raise

    await replies_repo.mark_reply_sent(
        reply["id"],
        from_email=credentials["email"],
        mailbox_id=mailbox["id"],
        rfc_message_id=result.message_id,
    )
    if reply.get("lead_id"):
        await leads_repo.record_event(
            workspace_id,
            reply["lead_id"],
            "reply_sent",
            node_id="negotiator",
            payload={"subject": reply["subject"], "message_id": reply["id"]},
        )
    log.info("sending.reply_sent", to=to_email, campaign=reply.get("campaign_id"))
    return True


async def _recipient_refused(
    exc: RecipientRefused, *, workspace_id: str, to_email: str, lead_id: str, enrollment_id: str
) -> None:
    """What a refused recipient means: the address is done, the mailbox is fine.

    A `550 5.1.1` at send time is the same fact a verification probe would have found,
    arriving late. It is recorded where the verifier will read it (`address_outcomes`),
    written on the lead so the campaign shows why, suppressed so no other sequence in
    the workspace tries again, and the enrolment ends as bounced. A refusal that is not
    about the mailbox (a policy code, a full inbox) still ends the enrolment, since the
    message did not go, but does not condemn the address.
    """
    bounce = parse_bounce(f"{exc.code} {exc.reply}", expected_recipient=to_email)
    hard = bounce is not None and bounce.hard
    reason = bounce.reason if bounce is not None else "delivery_failed"

    if hard:
        lead = (await leads_repo.get_many([lead_id]))[0] if lead_id else None
        await domains_repo.record_outcome(
            to_email,
            "bounced",
            pattern=domains_repo.pattern_for(lead, to_email),
            smtp_code=exc.code,
        )
        await sequences_repo.suppress(
            workspace_id, email=to_email, reason="bounced", note=f"Refused at send: {exc.code}"
        )
    if lead_id:
        await leads_repo.merge_data(
            lead_id,
            {
                "email_status": "invalid" if hard else "risky",
                "email_verification_method": "delivery",
                "email_verification_reason": reason,
            },
        )
        await leads_repo.record_event(
            workspace_id,
            lead_id,
            "email_bounced",
            node_id="sending",
            payload={"code": exc.code, "reason": reason, "at": "send"},
        )
    if enrollment_id:
        await sequences_repo.finish(enrollment_id, "bounced", f"Recipient refused: {exc.code}")
    log.info("sending.recipient_refused", to=to_email, code=exc.code, hard=hard)


async def _references_for(reply: dict) -> str:
    """The References header: every id in the thread, oldest first, then the one answered.

    Mail clients thread on References more reliably than on In-Reply-To alone, and a
    reply that lands outside the conversation reads as a cold email all over again.
    """
    ids: list[str] = []
    for item in await replies_repo.thread(reply):
        rfc_id = str(item.get("message_id") or "")
        if rfc_id and item["id"] != reply["id"] and rfc_id not in ids:
            ids.append(rfc_id)
    in_reply_to = str(reply.get("in_reply_to") or "")
    if in_reply_to and in_reply_to not in ids:
        ids.append(in_reply_to)
    return " ".join(ids)


async def _process(enrollment: dict) -> bool:
    """Send the next step for one enrolment. False when it was deferred or stopped."""
    sequence = await db.fetchrow("SELECT * FROM sequences WHERE id = $1", enrollment["sequence_id"])
    if sequence is None:
        await sequences_repo.finish(enrollment["id"], "failed", "Sequence no longer exists")
        return False

    workspace_id = enrollment["workspace_id"]
    steps = await sequences_repo.get_steps(str(sequence["id"]))
    next_index = int(enrollment["current_step"])

    if next_index >= len(steps):
        await sequences_repo.finish(enrollment["id"], "completed")
        return False

    step = steps[next_index]

    leads = await leads_repo.get_many([enrollment["lead_id"]])
    if not leads:
        await sequences_repo.finish(enrollment["id"], "failed", "Lead no longer exists")
        return False
    lead = leads[0]
    values = leads_repo.flatten(lead)

    to_email = str(lead.get("email") or values.get("email") or "").strip()
    if not to_email:
        await sequences_repo.finish(enrollment["id"], "failed", "No email address")
        return False

    # Checked on every step, not just at enrolment: someone may have unsubscribed from
    # email one while step two was already scheduled.
    if await sequences_repo.is_suppressed(workspace_id, to_email):
        await sequences_repo.finish(enrollment["id"], "unsubscribed", "Address is suppressed")
        return False

    mailbox = await _resolve_mailbox(workspace_id, sequence)
    if mailbox is None:
        # Nothing to send from yet. Hold rather than fail, so connecting a mailbox later
        # resumes the campaign on its own.
        await sequences_repo.reschedule(
            enrollment["id"], minutes=60, reason=sequences_repo.MAILBOX_UNAVAILABLE
        )
        return False

    workspace = await db.fetchrow("SELECT * FROM workspaces WHERE id = $1", workspace_id)
    if not _inside_send_window(workspace):
        await sequences_repo.reschedule(
            enrollment["id"],
            minutes=_minutes_to_window(workspace),
            reason=sequences_repo.OUTSIDE_SEND_WINDOW,
        )
        return False

    if not await sequences_repo.claim_send_slot(mailbox["id"]):
        # Today's budget is spent. Try again tomorrow morning.
        await sequences_repo.reschedule(
            enrollment["id"],
            minutes=_minutes_until_cap_resets(workspace),
            reason=sequences_repo.DAILY_CAP_REACHED,
        )
        return False

    try:
        # Written per recipient at send time, from this step's instruction plus whatever the
        # research nodes gathered about this specific lead.
        brand_row = await brands_repo.resolve_for_campaign(str(sequence["campaign_id"]))
        # Step one starts a fresh thread, including when a completed sequence is explicitly
        # restarted. Later steps use the newest step-one message from this send cycle.
        thread = await sequences_repo.thread_for(enrollment["id"]) if next_index > 0 else {}
        campaign_id = str(sequence["campaign_id"])
        brief = await db.fetchval("SELECT goal_prompt FROM campaigns WHERE id = $1", campaign_id)
        # Only a first email's subject is seen; follow-ups ride its thread.
        recent_subjects = (
            await sequences_repo.opening_subjects(campaign_id) if next_index == 0 else []
        )

        draft = await draft_email(
            UsageContext(
                workspace_id=workspace_id,
                campaign_id=str(sequence["campaign_id"]),
                node_id=sequence["node_id"],
            ),
            DraftRequest(
                step_number=next_index + 1,
                total_steps=len(steps),
                step_label=step["label"],
                step_prompt=step["prompt"],
                subject_hint=step["subject_hint"],
                sender_name=mailbox.get("display_name") or "",
                lead=values,
                previous_steps=(await _previous_steps(enrollment["id"]) if next_index > 0 else []),
                campaign_brief=str(brief or ""),
                recent_subjects=recent_subjects,
            ),
            brand=Brand.from_row(brand_row),
        )

        credentials = await sequences_repo.smtp_credentials(mailbox["id"])

        subject = draft.subject
        if thread.get("subject") and next_index > 0:
            # Follow-ups keep the original subject so they thread in the recipient's client.
            subject = (
                thread["subject"]
                if thread["subject"].startswith("Re:")
                else f"Re: {thread['subject']}"
            )

        outgoing = smtp.OutgoingEmail(
            to_email=to_email,
            subject=subject,
            body_html=draft.body_html,
            from_email=credentials["email"],
            from_name=credentials["display_name"],
            in_reply_to=thread.get("message_id", ""),
            references=thread.get("message_id", ""),
        )

        # A human does not send three emails in the same second. Jitter is cheap insurance.
        await _jitter()
    except Exception:
        # No SMTP call happened, so this reservation cannot represent a possibly-sent email.
        await sequences_repo.release_send_slot(mailbox["id"])
        raise

    try:
        result = await smtp.send(credentials, outgoing)
    except ProviderError as exc:
        refused = isinstance(exc, RecipientRefused)
        await sequences_repo.record_message(
            workspace_id=workspace_id,
            campaign_id=str(sequence["campaign_id"]),
            enrollment_id=enrollment["id"],
            lead_id=lead["id"],
            mailbox_id=mailbox["id"],
            step_number=next_index + 1,
            to_email=to_email,
            from_email=credentials["email"],
            subject=subject,
            body_html=draft.body_html,
            message_id="",
            status="bounced" if refused else "failed",
            error=str(exc),
        )
        if isinstance(exc, RecipientRefused):
            # The server refused the recipient, not us. That is a fact about the address:
            # it ends this enrolment and marks the lead, and leaves the mailbox alone.
            await _recipient_refused(
                exc,
                workspace_id=workspace_id,
                to_email=to_email,
                lead_id=lead["id"],
                enrollment_id=enrollment["id"],
            )
            return False
        if not exc.retryable:
            await sequences_repo.set_mailbox_status(mailbox["id"], "error", str(exc))
        raise

    await sequences_repo.record_message(
        workspace_id=workspace_id,
        campaign_id=str(sequence["campaign_id"]),
        enrollment_id=enrollment["id"],
        lead_id=lead["id"],
        mailbox_id=mailbox["id"],
        step_number=next_index + 1,
        to_email=to_email,
        from_email=credentials["email"],
        subject=subject,
        body_html=draft.body_html,
        message_id=result.message_id,
        in_reply_to=thread.get("message_id", ""),
        thread_id=thread.get("thread_id") or result.message_id,
        status="sent",
    )

    await leads_repo.set_stage([lead["id"]], "contacted")
    await leads_repo.record_event(
        workspace_id,
        lead["id"],
        "email_sent",
        node_id=sequence["node_id"],
        payload={"step": next_index + 1, "subject": subject},
    )

    if next_index + 1 >= len(steps):
        await sequences_repo.finish(enrollment["id"], "completed")
    else:
        await sequences_repo.advance(
            enrollment["id"],
            step_number=next_index + 1,
            delay_days=int(steps[next_index + 1]["delay_days"] or 1),
        )

    log.info(
        "sending.sent", to=to_email, step=next_index + 1, campaign=str(sequence["campaign_id"])
    )
    return True


async def _previous_steps(enrollment_id: str) -> list[dict]:
    """What this send cycle already said, so a follow-up can say something else.

    The body is the point: the writer was once told "do not repeat what was said" and
    shown only the dates it was said on.
    """
    rows = await db.fetch(
        """
        SELECT step_number, subject, sent_at, body_html
          FROM messages
         WHERE enrollment_id = $1
           AND direction = 'outbound'
           AND status = 'sent'
           AND created_at >= coalesce(
               (SELECT max(created_at) FROM messages
                 WHERE enrollment_id = $1 AND direction = 'outbound'
                   AND status = 'sent' AND step_number = 1),
               '-infinity'::timestamptz
           )
         ORDER BY step_number
        """,
        enrollment_id,
    )
    return [
        {
            "step": r["step_number"],
            "subject": r["subject"],
            "sent_at": str(r["sent_at"])[:10],
            "body": plain_text(r["body_html"] or "")[:1200],
        }
        for r in rows
    ]


async def _resolve_mailbox(workspace_id: str, sequence: dict) -> dict | None:
    if sequence.get("mailbox_id"):
        mailbox = await sequences_repo.get_mailbox(str(sequence["mailbox_id"]))
        if mailbox["status"] == "active":
            return mailbox
    return await sequences_repo.default_mailbox(workspace_id)


def _workspace_now(workspace: dict | None) -> datetime:
    return window.now_in(workspace)


def _inside_send_window(workspace: dict | None) -> bool:
    """Whether the workspace's own window is open right now.

    Cold email that arrives at 3am local time reads as automated, because it is. Which
    hours count as 3am is entirely the customer's call: see `core.mail.window`.
    """
    return window.is_open_at(workspace, _workspace_now(workspace))


def _minutes_to_window(workspace: dict | None) -> int:
    """Roughly how long until the window opens again. Coarse on purpose: the tick re-checks."""
    return window.minutes_until_open(workspace)


def _minutes_until_cap_resets(workspace: dict | None) -> int:
    """How long until the mailbox has budget again, and the window is open to spend it.

    The counter resets on the database's own date rollover, which is UTC midnight, not the
    workspace's. Waiting for the first open hour after that keeps a capped enrolment from
    waking every minute through the night.
    """
    reset = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return window.minutes_until_open(workspace, not_before=reset)


async def _jitter() -> None:
    import asyncio

    await asyncio.sleep(random.uniform(1.0, 6.0))  # noqa: S311 - timing spread, not crypto


async def _schedule_next_tick(delay_seconds: float) -> None:
    """Queue the next tick, collapsing duplicates that target the same minute."""
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    bucket = int(due.timestamp() // 60)
    await queue.enqueue(TICK, {}, run_at=due, dedupe_key=f"{TICK}:{bucket}")


async def ensure_tick_scheduled() -> None:
    """Make sure the loop is alive.

    Called at worker start and periodically after, so a tick lost to a crash or a
    dead-letter restarts the loop rather than leaving every campaign silently unsent.
    Several workers calling this at once collapse to one tick via the bucketed key.
    """
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')", TICK
    )
    if int(pending or 0) == 0:
        await _schedule_next_tick(5)
