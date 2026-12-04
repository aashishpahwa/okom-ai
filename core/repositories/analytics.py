"""Read-only aggregates for the dashboard, campaign analytics and the reply inbox.

Everything here already existed in the schema and had no way of reaching a screen: leads
carry a stage, `messages` records every send with its open and reply timestamps, and
`lead_events` is a per-lead audit trail. The product was storing the numbers a cold
outreach operator actually judges a campaign by, and then showing them a flowchart.

These are deliberately aggregate queries rather than "fetch everything and count in
Python". A workspace with 50k leads should cost one indexed scan per panel, not a transfer
of the whole lead table into the API process.
"""

from __future__ import annotations

from typing import Any

from core import db

# The lead lifecycle in order, so the funnel renders in a fixed, meaningful sequence
# rather than in whatever order Postgres grouped the rows.
STAGE_ORDER = [
    "discovered",
    "researching",
    "awaiting_review",
    "approved",
    "rejected",
    "awaiting_verification",
    "enrolled",
    "contacted",
    "replied",
    "closed",
]


async def campaign_stats(campaign_id: str) -> dict[str, Any]:
    """Funnel, sending outcomes and spend for one campaign.

    Reply rate is measured against messages *delivered*, not messages queued: a campaign
    that failed to send half its mail should not look like it had a poor reply rate.
    """
    stage_rows = await db.fetch(
        "SELECT stage, count(*) AS n FROM leads WHERE campaign_id = $1 GROUP BY stage",
        campaign_id,
    )
    by_stage = {row["stage"]: int(row["n"]) for row in stage_rows}

    messages = await db.fetchrow(
        """
        SELECT
          count(*)                                            AS total,
          count(*) FILTER (WHERE status = 'sent')             AS sent,
          count(*) FILTER (WHERE status = 'pending')          AS pending,
          count(*) FILTER (WHERE status = 'failed')           AS failed,
          count(*) FILTER (WHERE status = 'bounced')          AS bounced,
          count(*) FILTER (WHERE opened_at IS NOT NULL)       AS opened,
          count(*) FILTER (WHERE replied_at IS NOT NULL)      AS replied
        FROM messages
        WHERE campaign_id = $1 AND direction = 'outbound'
        """,
        campaign_id,
    )

    enrollments = await db.fetchrow(
        """
        SELECT
          count(*)                                       AS total,
          count(*) FILTER (WHERE e.status = 'active')    AS active,
          count(*) FILTER (WHERE e.status = 'paused')    AS held,
          count(*) FILTER (WHERE e.status = 'completed') AS completed,
          count(*) FILTER (WHERE e.status = 'replied')   AS replied,
          count(*) FILTER (WHERE e.status = 'bounced')   AS bounced,
          count(*) FILTER (WHERE e.status = 'unsubscribed') AS unsubscribed,
          count(*) FILTER (WHERE e.status = 'failed')    AS failed
        FROM enrollments e
        JOIN sequences s ON s.id = e.sequence_id
        WHERE s.campaign_id = $1
        """,
        campaign_id,
    )

    campaign = await db.fetchrow(
        "SELECT spent_credits, budget_credits, started_at, completed_at"
        " FROM campaigns WHERE id = $1",
        campaign_id,
    )

    # Daily sends and replies, for the sparkline. generate_series rather than a plain
    # GROUP BY so a day with no activity is a zero in the chart instead of a gap.
    series = await db.fetch(
        """
        SELECT d::date AS day,
               coalesce(m.sent, 0)    AS sent,
               coalesce(m.replied, 0) AS replied
        FROM generate_series(current_date - interval '29 days', current_date, '1 day') d
        LEFT JOIN (
          SELECT date_trunc('day', coalesce(sent_at, created_at))::date AS day,
                 count(*) FILTER (WHERE status = 'sent')                AS sent,
                 count(*) FILTER (WHERE replied_at IS NOT NULL)         AS replied
          FROM messages
          WHERE campaign_id = $1 AND direction = 'outbound'
          GROUP BY 1
        ) m ON m.day = d::date
        ORDER BY 1
        """,
        campaign_id,
    )

    sent_counts = _counts(
        messages, "total", "sent", "pending", "failed", "bounced", "opened", "replied"
    )
    delivered = sent_counts["sent"]
    return {
        "funnel": [
            {"stage": stage, "count": by_stage.get(stage, 0)}
            for stage in STAGE_ORDER
            if by_stage.get(stage)
        ],
        "leads_total": sum(by_stage.values()),
        "messages": sent_counts,
        "enrollments": _counts(
            enrollments,
            "total",
            "active",
            "held",
            "completed",
            "replied",
            "bounced",
            "unsubscribed",
            "failed",
        ),
        "rates": {
            "open": _rate(sent_counts["opened"], delivered),
            "reply": _rate(sent_counts["replied"], delivered),
            "bounce": _rate(sent_counts["bounced"], delivered),
        },
        "credits": {
            "spent": int((campaign or {}).get("spent_credits") or 0),
            "budget": int((campaign or {}).get("budget_credits") or 0),
        },
        "started_at": campaign["started_at"] if campaign else None,
        "completed_at": campaign["completed_at"] if campaign else None,
        "series": [
            {
                "day": row["day"].isoformat(),
                "sent": int(row["sent"]),
                "replied": int(row["replied"]),
            }
            for row in series
        ],
    }


async def workspace_overview(workspace_id: str) -> dict[str, Any]:
    """The numbers the dashboard leads with, in one round trip per panel."""
    campaigns = await db.fetchrow(
        """
        SELECT count(*)                                   AS total,
               count(*) FILTER (WHERE status = 'running') AS running,
               count(*) FILTER (WHERE status = 'draft')   AS draft,
               count(*) FILTER (WHERE status = 'paused')  AS paused
        FROM campaigns WHERE workspace_id = $1
        """,
        workspace_id,
    )

    leads = await db.fetchrow(
        """
        SELECT count(*)                                        AS total,
               count(*) FILTER (WHERE stage = 'contacted')     AS contacted,
               count(*) FILTER (WHERE stage = 'replied')       AS replied,
               count(*) FILTER (WHERE stage = 'awaiting_review') AS awaiting_review
        FROM leads WHERE workspace_id = $1
        """,
        workspace_id,
    )

    messages = await db.fetchrow(
        """
        SELECT count(*) FILTER (WHERE direction = 'outbound' AND status = 'sent') AS sent,
          count(*) FILTER (WHERE direction = 'outbound' AND opened_at IS NOT NULL) AS opened,
          count(*) FILTER (WHERE direction = 'outbound' AND replied_at IS NOT NULL) AS replied,
          count(*) FILTER (WHERE direction = 'outbound' AND status = 'sent'
                           AND sent_at > now() - interval '7 days')                AS sent_7d
        FROM messages WHERE workspace_id = $1
        """,
        workspace_id,
    )

    series = await db.fetch(
        """
        SELECT d::date AS day,
               coalesce(m.sent, 0)    AS sent,
               coalesce(m.replied, 0) AS replied
        FROM generate_series(current_date - interval '13 days', current_date, '1 day') d
        LEFT JOIN (
          SELECT date_trunc('day', coalesce(sent_at, created_at))::date AS day,
                 count(*) FILTER (WHERE status = 'sent')                AS sent,
                 count(*) FILTER (WHERE replied_at IS NOT NULL)         AS replied
          FROM messages
          WHERE workspace_id = $1 AND direction = 'outbound'
          GROUP BY 1
        ) m ON m.day = d::date
        ORDER BY 1
        """,
        workspace_id,
    )

    # Everything blocking the operator, in one list. A pending approval stops a campaign
    # dead, so it belongs on the dashboard rather than only inside the campaign it paused.
    pending = await db.fetch(
        """
        SELECT a.id, a.campaign_id, a.kind, a.title, a.created_at, c.name AS campaign_name,
               coalesce(jsonb_array_length(a.payload -> 'lead_ids'), 0) AS lead_count
        FROM approvals a
        JOIN campaigns c ON c.id = a.campaign_id
        WHERE a.workspace_id = $1 AND a.status = 'pending'
        ORDER BY a.created_at
        LIMIT 10
        """,
        workspace_id,
    )

    # A run that finished holding people is blocked on the operator just as surely as a
    # review is: nothing goes out until someone approves them. One row per campaign.
    held = await db.fetch(
        """
        SELECT s.campaign_id, c.name AS campaign_name, count(*) AS lead_count,
               min(e.created_at) AS created_at
        FROM enrollments e
        JOIN sequences s ON s.id = e.sequence_id
        JOIN campaigns c ON c.id = s.campaign_id
        WHERE e.workspace_id = $1 AND e.status = 'paused'
        GROUP BY s.campaign_id, c.name
        ORDER BY min(e.created_at)
        LIMIT 10
        """,
        workspace_id,
    )

    mailboxes = await db.fetchrow(
        """
        SELECT count(*)                                     AS total,
               count(*) FILTER (WHERE status = 'active')    AS active,
               count(*) FILTER (WHERE status = 'error')     AS errored,
               coalesce(sum(mailbox_remaining_today(id)), 0) AS remaining_today
        FROM mailboxes WHERE workspace_id = $1
        """,
        workspace_id,
    )

    # What the Inbox badge should count: replies nobody has opened, and replies that are
    # stopped until a person acts (an escalation, or a draft waiting to be read). The
    # sidebar used to show the number of leads at stage `replied`, which never went down.
    inbox_state = await db.fetchrow(
        """
        SELECT count(*) FILTER (WHERE m.opened_at IS NULL) AS unread,
               count(*) FILTER (
                 WHERE m.reply_escalation <> ''
                    OR EXISTS (SELECT 1 FROM approvals a
                               WHERE a.kind = 'reply_draft' AND a.status = 'pending'
                                 AND a.payload ->> 'message_id' = m.id::text)
               ) AS waiting
        FROM messages m
        WHERE m.workspace_id = $1 AND m.direction = 'inbound'
        """,
        workspace_id,
    )

    message_counts = _counts(messages, "sent", "opened", "replied", "sent_7d")
    delivered = message_counts["sent"]
    return {
        "campaigns": _counts(campaigns, "total", "running", "draft", "paused"),
        "leads": _counts(leads, "total", "contacted", "replied", "awaiting_review"),
        "inbox": _counts(inbox_state, "unread", "waiting"),
        "messages": message_counts,
        "mailboxes": _counts(mailboxes, "total", "active", "errored", "remaining_today"),
        "rates": {
            "open": _rate(message_counts["opened"], delivered),
            "reply": _rate(message_counts["replied"], delivered),
        },
        "series": [
            {
                "day": row["day"].isoformat(),
                "sent": int(row["sent"]),
                "replied": int(row["replied"]),
            }
            for row in series
        ],
        "pending_approvals": [
            {
                "id": str(row["id"]),
                "campaign_id": str(row["campaign_id"]),
                "campaign_name": row["campaign_name"],
                "kind": row["kind"],
                "title": row["title"],
                "lead_count": int(row["lead_count"]),
                "created_at": row["created_at"],
            }
            for row in pending
        ]
        + [
            {
                "id": f"send:{row['campaign_id']}",
                "campaign_id": str(row["campaign_id"]),
                "campaign_name": row["campaign_name"],
                "kind": "send_approval",
                "title": "Ready to email, waiting for your yes",
                "lead_count": int(row["lead_count"]),
                "created_at": row["created_at"],
            }
            for row in held
        ],
    }


async def lead_timeline(lead_id: str) -> list[dict[str, Any]]:
    """Everything that happened to one lead, newest first.

    Events and messages are two tables telling one story, so they are merged here rather
    than in the client: "researched, approved, emailed, opened, replied" only reads as a
    story if it is one ordered list.
    """
    events = await db.fetch(
        "SELECT event_type, node_id, payload, created_at FROM lead_events"
        " WHERE lead_id = $1 ORDER BY created_at DESC LIMIT 200",
        lead_id,
    )
    messages = await db.fetch(
        """
        SELECT id, direction, step_number, subject, body_html, status, error,
               from_email, to_email, sent_at, opened_at, replied_at, created_at
        FROM messages WHERE lead_id = $1 ORDER BY created_at DESC LIMIT 100
        """,
        lead_id,
    )

    items: list[dict[str, Any]] = [
        {
            "kind": "event",
            "type": row["event_type"],
            "node_id": row["node_id"],
            "payload": row["payload"],
            "at": row["created_at"],
        }
        for row in events
    ]
    items += [
        {
            "kind": "message",
            "type": "reply" if row["direction"] == "inbound" else "email",
            "id": str(row["id"]),
            "direction": row["direction"],
            "step_number": row["step_number"],
            "subject": row["subject"],
            "body_html": row["body_html"],
            "status": row["status"],
            "error": row["error"],
            "from_email": row["from_email"],
            "to_email": row["to_email"],
            "sent_at": row["sent_at"],
            "opened_at": row["opened_at"],
            "replied_at": row["replied_at"],
            "at": row["sent_at"] or row["created_at"],
        }
        for row in messages
    ]

    items.sort(key=lambda item: item["at"], reverse=True)
    return items


async def inbox(
    workspace_id: str,
    *,
    campaign_id: str | None = None,
    unread_only: bool = False,
    label: str | None = None,
    needs_human: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Replies across every campaign, which is where an operator actually spends their day.

    A reply is recorded two ways depending on how it arrived: as an inbound `messages` row
    from the IMAP poller, and as a `replied_at` stamp on the outbound message it answers.
    This reads the inbound rows and carries the lead and campaign along, so the screen can
    show who replied without a second lookup per row.
    """
    where = ["m.workspace_id = $1", "m.direction = 'inbound'"]
    params: list[Any] = [workspace_id]

    if campaign_id:
        params.append(campaign_id)
        where.append(f"m.campaign_id = ${len(params)}")
    if unread_only:
        where.append("m.opened_at IS NULL")
    if label:
        params.append(label)
        where.append(f"m.reply_label = ${len(params)}")
    if needs_human:
        # Escalated by the negotiator, or drafted and waiting for someone to read it.
        where.append(
            "(m.reply_escalation <> '' OR EXISTS ("
            "SELECT 1 FROM approvals a WHERE a.kind = 'reply_draft' AND a.status = 'pending'"
            " AND a.payload ->> 'message_id' = m.id::text))"
        )

    clause = " AND ".join(where)
    total = int(await db.fetchval(f"SELECT count(*) FROM messages m WHERE {clause}", *params) or 0)

    params += [limit, offset]
    rows = await db.fetch(
        f"""
        SELECT m.id, m.campaign_id, m.lead_id, m.subject, m.body_html, m.from_email,
               m.to_email, m.created_at, m.opened_at, m.thread_id,
               m.reply_label, m.reply_escalation,
               c.name AS campaign_name,
               l.external_key AS lead_key, l.stage AS lead_stage, l.data AS lead_data,
               (SELECT a.id FROM approvals a
                 WHERE a.kind = 'reply_draft' AND a.status = 'pending'
                   AND a.payload ->> 'message_id' = m.id::text
                 LIMIT 1) AS draft_id,
               (SELECT r.status FROM messages r
                 WHERE r.reply_to_message_id = m.id AND r.direction = 'outbound'
                 ORDER BY r.created_at DESC LIMIT 1) AS reply_status
        FROM messages m
        LEFT JOIN campaigns c ON c.id = m.campaign_id
        LEFT JOIN leads l     ON l.id = m.lead_id
        WHERE {clause}
        ORDER BY m.created_at DESC
        LIMIT ${len(params) - 1} OFFSET ${len(params)}
        """,
        *params,
    )

    return {
        "total": total,
        "messages": [
            {
                "id": str(row["id"]),
                "campaign_id": str(row["campaign_id"]) if row["campaign_id"] else None,
                "campaign_name": row["campaign_name"],
                "lead_id": str(row["lead_id"]) if row["lead_id"] else None,
                "lead_key": row["lead_key"],
                "lead_stage": row["lead_stage"],
                "lead_data": row["lead_data"] or {},
                "subject": row["subject"],
                "body_html": row["body_html"],
                "from_email": row["from_email"],
                "to_email": row["to_email"],
                "thread_id": row["thread_id"],
                "read": row["opened_at"] is not None,
                "created_at": row["created_at"],
                "reply_label": row["reply_label"],
                "reply_escalation": row["reply_escalation"],
                "draft_id": str(row["draft_id"]) if row["draft_id"] else None,
                "reply_status": row["reply_status"],
            }
            for row in rows
        ],
    }


async def mark_read(workspace_id: str, message_id: str, read: bool = True) -> None:
    """Inbound mail has no open tracking, so `opened_at` doubles as the read flag.

    The timestamp is set in SQL rather than passed in, so it comes from the database clock
    and cannot be a Python `datetime` with the wrong tzinfo.
    """
    await db.execute(
        "UPDATE messages SET opened_at = CASE WHEN $3 THEN now() ELSE NULL END"
        " WHERE id = $1 AND workspace_id = $2 AND direction = 'inbound'",
        message_id,
        workspace_id,
        read,
    )


def _counts(row: Any | None, *keys: str) -> dict[str, int]:
    """Named integer columns out of one aggregate row.

    Spelling the keys out rather than walking the record fixes the response shape at the
    call site, so adding a column to the query cannot silently change the API contract --
    and a missing row yields zeros, so a brand-new workspace renders as an empty dashboard
    rather than an error.
    """
    if row is None:
        return dict.fromkeys(keys, 0)
    return {key: int(row[key] or 0) for key in keys}


def _rate(part: int, whole: int) -> float:
    """A percentage, rounded to one place. Zero denominators are 0, not a divide error."""
    return round(part * 100 / whole, 1) if whole else 0.0
