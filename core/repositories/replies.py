"""Inbound replies, their labels, and the drafts the negotiator writes for them.

A reply is the only outcome cold outreach exists to produce, so everything here is about
what happens in the minutes after one lands: record it against the thread it answers,
label it, and either draft an answer or hand it to a person.
"""

from __future__ import annotations

from typing import Any

from core import db
from core.errors import NotFound
from core.mail.quoting import strip_quoted_history

LABELS: tuple[str, ...] = (
    "interested",
    "objection",
    "not_now",
    "wrong_person",
    "out_of_office",
    "unsubscribe",
    "bounce",
)
# Labels a reply is drafted for. The rest end the conversation or need no answer.
NEGOTIABLE_LABELS: frozenset[str] = frozenset({"interested", "objection", "not_now"})
# Labels a workspace may opt into sending without review. Deliberately the same set.
AUTO_SEND_LABELS: tuple[str, ...] = ("interested", "objection", "not_now")

PROCESS_JOB = "reply.process"


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in (
        "id",
        "workspace_id",
        "campaign_id",
        "enrollment_id",
        "lead_id",
        "mailbox_id",
        "reply_to_message_id",
        "run_id",
    ):
        if out.get(key) is not None:
            out[key] = str(out[key])
    return out


def process_dedupe_key(message_id: str) -> str:
    return f"{PROCESS_JOB}:{message_id}"


# ─── Inbound ─────────────────────────────────────────────────────────────────


async def record_inbound(
    *,
    workspace_id: str,
    from_email: str,
    to_email: str,
    subject: str,
    body_html: str,
    message_id: str = "",
    in_reply_to: str = "",
    references: str = "",
    require_match: bool = False,
) -> dict[str, Any] | None:
    """Store an inbound email and queue its classification.

    The lead, campaign and enrolment are found through the outbound message this one
    answers (In-Reply-To or References), falling back to the newest outbound message sent
    to the sender. An inbound row with no match is still stored: the inbox shows it and
    the classifier still labels it, it just has no thread to negotiate in.

    `require_match=True` is what the mailbox reader passes: a customer's inbox is full of
    mail that has nothing to do with any campaign, and none of it should reach the inbox
    screen or spend a credit on classification. Returns None when nothing matched.

    A message id already recorded for this workspace is returned as it is, with
    `duplicate` set, so a read interrupted before its bookkeeping cannot double up.
    """
    if message_id:
        existing = await db.fetchrow(
            "SELECT * FROM messages WHERE workspace_id = $1 AND direction = 'inbound'"
            " AND message_id = $2",
            workspace_id,
            message_id,
        )
        if existing is not None:
            return {**_clean(existing), "duplicate": True}

    referenced = [ref for ref in (in_reply_to, *references.split()) if ref]
    original = None
    if referenced:
        original = await db.fetchrow(
            """
            SELECT * FROM messages
             WHERE workspace_id = $1 AND direction = 'outbound' AND message_id = ANY($2::text[])
             ORDER BY created_at DESC LIMIT 1
            """,
            workspace_id,
            referenced,
        )
    if original is None and from_email:
        original = await db.fetchrow(
            """
            SELECT * FROM messages
             WHERE workspace_id = $1 AND direction = 'outbound' AND status = 'sent'
               AND lower(to_email) = lower($2)
             ORDER BY created_at DESC LIMIT 1
            """,
            workspace_id,
            from_email.strip(),
        )

    if original is None and require_match:
        return None

    body_stripped = strip_quoted_history(body_html)

    async with db.transaction() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO messages
                (workspace_id, campaign_id, enrollment_id, lead_id, mailbox_id, direction,
                 step_number, to_email, from_email, subject, body_html, body_stripped,
                 message_id, in_reply_to, thread_id, status)
            VALUES ($1, $2, $3, $4, $5, 'inbound', 0, $6, $7, $8, $9, $10, $11, $12, $13,
                    'received')
            RETURNING *
            """,
            workspace_id,
            original["campaign_id"] if original else None,
            original["enrollment_id"] if original else None,
            original["lead_id"] if original else None,
            original["mailbox_id"] if original else None,
            to_email.strip().lower(),
            from_email.strip().lower(),
            subject,
            body_html,
            body_stripped,
            message_id,
            in_reply_to,
            (original["thread_id"] or original["message_id"]) if original else "",
        )
        if original is not None:
            await conn.execute(
                "UPDATE messages SET replied_at = coalesce(replied_at, now()) WHERE id = $1",
                original["id"],
            )
        # The queue import is local so this module stays importable from the API without
        # dragging the worker registry in.
        from core.queue import queue

        await queue.enqueue(
            PROCESS_JOB,
            {"message_id": str(row["id"])},
            workspace_id=workspace_id,
            priority=5,
            dedupe_key=process_dedupe_key(str(row["id"])),
            conn=conn,
        )
    return {**_clean(row), "duplicate": False}


async def get_message(message_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM messages WHERE id = $1", message_id)
    if row is None:
        raise NotFound(f"Message {message_id} not found")
    return _clean(row)


async def unqueued_inbound(limit: int = 50) -> list[dict[str, str]]:
    """Inbound rows nothing has queued for classification.

    A catch-up for rows written by a path that did not call `record_inbound`. Anything
    that has ever had a job, whatever its outcome, is left alone: the handler records a
    label or an escalation on every completed run, so a row still here with a dead job
    is one an operator should look at rather than one to retry forever.
    """
    rows = await db.fetch(
        """
        SELECT m.id, m.workspace_id FROM messages m
         WHERE m.direction = 'inbound' AND m.reply_label IS NULL AND m.reply_escalation = ''
           AND NOT EXISTS (
               SELECT 1 FROM jobs j WHERE j.dedupe_key = $1 || m.id::text
           )
         ORDER BY m.created_at
         LIMIT $2
        """,
        f"{PROCESS_JOB}:",
        limit,
    )
    return [{"id": str(r["id"]), "workspace_id": str(r["workspace_id"])} for r in rows]


async def set_label(
    message_id: str, label: str | None, *, escalation: str = "", conn: Any | None = None
) -> None:
    if label is not None and label not in LABELS:
        raise ValueError(f"Unknown reply label {label!r}")
    sql = (
        "UPDATE messages SET reply_label = $2, reply_escalation = $3,"
        " reply_labeled_at = now() WHERE id = $1"
    )
    args = (message_id, label, escalation[:200])
    if conn is not None:
        await conn.execute(sql, *args)
    else:
        await db.execute(sql, *args)


async def thread(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Every message in the conversation this one belongs to, oldest first.

    Matched by thread_id when the mail carried one, else by lead and campaign, so a reply
    that arrived without threading headers still gets its history.
    """
    if message.get("thread_id"):
        rows = await db.fetch(
            """
            SELECT * FROM messages
             WHERE workspace_id = $1 AND thread_id = $2 AND status <> 'failed'
             ORDER BY created_at
            """,
            message["workspace_id"],
            message["thread_id"],
        )
    elif message.get("lead_id"):
        rows = await db.fetch(
            """
            SELECT * FROM messages
             WHERE workspace_id = $1 AND lead_id = $2 AND status <> 'failed'
               AND campaign_id IS NOT DISTINCT FROM $3
             ORDER BY created_at
            """,
            message["workspace_id"],
            message["lead_id"],
            message.get("campaign_id"),
        )
    else:
        rows = await db.fetch("SELECT * FROM messages WHERE id = $1", message["id"])
    return [_clean(r) for r in rows]


# ─── Drafts ──────────────────────────────────────────────────────────────────


async def create_draft_approval(
    *,
    workspace_id: str,
    campaign_id: str,
    message_id: str,
    label: str,
    title: str,
    instructions: str,
    draft: dict[str, Any],
) -> str:
    """Park a drafted reply for a human. Idempotent per inbound message."""
    existing = await db.fetchval(
        """
        SELECT id FROM approvals
         WHERE kind = 'reply_draft' AND payload ->> 'message_id' = $1 AND status = 'pending'
        """,
        message_id,
    )
    if existing:
        return str(existing)

    approval_id = await db.fetchval(
        """
        INSERT INTO approvals
            (workspace_id, campaign_id, run_id, node_id, kind, title, instructions, payload)
        VALUES ($1, $2, NULL, 'negotiator', 'reply_draft', $3, $4, $5)
        RETURNING id
        """,
        workspace_id,
        campaign_id,
        title,
        instructions,
        {"message_id": message_id, "label": label, **draft},
    )
    return str(approval_id)


async def pending_drafts(
    workspace_id: str, *, campaign_id: str | None = None
) -> list[dict[str, Any]]:
    where = ["a.workspace_id = $1", "a.kind = 'reply_draft'", "a.status = 'pending'"]
    params: list[Any] = [workspace_id]
    if campaign_id:
        params.append(campaign_id)
        where.append(f"a.campaign_id = ${len(params)}")
    rows = await db.fetch(
        f"""
        SELECT a.*, m.from_email, m.subject AS reply_subject, m.reply_label,
               c.name AS campaign_name, l.external_key AS lead_key
          FROM approvals a
          LEFT JOIN messages m ON m.id = (a.payload ->> 'message_id')::uuid
          LEFT JOIN campaigns c ON c.id = a.campaign_id
          LEFT JOIN leads l ON l.id = m.lead_id
         WHERE {" AND ".join(where)}
         ORDER BY a.created_at
        """,
        *params,
    )
    return [_clean(r) for r in rows]


async def get_draft(workspace_id: str, approval_id: str) -> dict[str, Any]:
    row = await db.fetchrow(
        "SELECT * FROM approvals WHERE id = $1 AND workspace_id = $2 AND kind = 'reply_draft'",
        approval_id,
        workspace_id,
    )
    if row is None:
        raise NotFound("Draft not found in this workspace.")
    return _clean(row)


async def resolve_draft(
    approval_id: str, *, approved: bool, resolved_by: str | None, sent_message_id: str = ""
) -> None:
    await db.execute(
        """
        UPDATE approvals
           SET status = $2, selection = $3, resolved_by = $4, resolved_at = now()
         WHERE id = $1 AND status = 'pending'
        """,
        approval_id,
        "approved" if approved else "rejected",
        [sent_message_id] if sent_message_id else [],
        resolved_by,
    )


# ─── Outbound replies ────────────────────────────────────────────────────────


async def schedule_reply(
    *,
    workspace_id: str,
    campaign_id: str | None,
    enrollment_id: str | None,
    lead_id: str | None,
    mailbox_id: str | None,
    reply_to_message_id: str,
    to_email: str,
    subject: str,
    body_html: str,
    in_reply_to: str,
    thread_id: str,
) -> str:
    """Queue an outbound reply for the send tick.

    Nothing is sent here. The row sits at 'pending' with `scheduled_at = now()` and the
    scheduler in worker/handlers/sending.py claims it, so a reply obeys the same window,
    daily cap and suppression list as a sequence step. A second call for the same inbound
    message returns the existing row rather than sending twice.
    """
    existing = await db.fetchval(
        """
        SELECT id FROM messages
         WHERE reply_to_message_id = $1 AND direction = 'outbound' AND status IN ('pending', 'sent')
        """,
        reply_to_message_id,
    )
    if existing:
        return str(existing)

    row = await db.fetchrow(
        """
        INSERT INTO messages
            (workspace_id, campaign_id, enrollment_id, lead_id, mailbox_id, direction,
             step_number, to_email, from_email, subject, body_html, message_id, in_reply_to,
             thread_id, status, reply_to_message_id, scheduled_at)
        VALUES ($1, $2, $3, $4, $5, 'outbound', 0, $6, '', $7, $8, '', $9, $10, 'pending',
                $11, now())
        RETURNING id
        """,
        workspace_id,
        campaign_id,
        enrollment_id,
        lead_id,
        mailbox_id,
        to_email,
        subject,
        body_html,
        in_reply_to,
        thread_id,
        reply_to_message_id,
    )
    assert row is not None  # noqa: S101 - INSERT ... RETURNING always yields a row
    return str(row["id"])


async def claim_due_replies(limit: int = 25) -> list[dict[str, Any]]:
    """Take the pending replies that are due, pushing them forward as part of the claim."""
    rows = await db.fetch(
        """
        UPDATE messages
           SET scheduled_at = now() + interval '10 minutes'
         WHERE id IN (
             SELECT id FROM messages
              WHERE direction = 'outbound' AND status = 'pending'
                AND scheduled_at IS NOT NULL AND scheduled_at <= now()
              ORDER BY scheduled_at
              FOR UPDATE SKIP LOCKED
              LIMIT $1
         )
        RETURNING *
        """,
        limit,
    )
    return [_clean(r) for r in rows]


async def defer_reply(message_id: str, *, minutes: int, reason: str) -> None:
    await db.execute(
        "UPDATE messages SET scheduled_at = now() + make_interval(mins => $2), error = $3"
        " WHERE id = $1",
        message_id,
        minutes,
        reason[:2000],
    )


async def mark_reply_sent(
    message_id: str, *, from_email: str, mailbox_id: str, rfc_message_id: str
) -> None:
    await db.execute(
        """
        UPDATE messages
           SET status = 'sent', sent_at = now(), scheduled_at = NULL, error = '',
               from_email = $2, mailbox_id = $3, message_id = $4
         WHERE id = $1
        """,
        message_id,
        from_email,
        mailbox_id,
        rfc_message_id,
    )


async def mark_reply_failed(message_id: str, error: str, *, terminal: bool) -> None:
    await db.execute(
        """
        UPDATE messages
           SET status = CASE WHEN $3 THEN 'failed' ELSE status END,
               scheduled_at = CASE WHEN $3 THEN NULL ELSE now() + interval '30 minutes' END,
               error = $2
         WHERE id = $1
        """,
        message_id,
        error[:2000],
        terminal,
    )
