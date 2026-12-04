"""Sequences, enrolments and mailboxes."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from core import db
from core.errors import NotFound
from core.mail import google_oauth
from core.security import decrypt, encrypt

MAILBOX_UNAVAILABLE = "mailbox_unavailable"
OUTSIDE_SEND_WINDOW = "outside_send_window"
DAILY_CAP_REACHED = "daily_cap_reached"
WAIT_REASONS = frozenset({MAILBOX_UNAVAILABLE, OUTSIDE_SEND_WINDOW, DAILY_CAP_REACHED})

# Sends the warm-up ramp adds per sending day. Matches the column default; named here so
# the API and the repository do not each carry their own copy of the number.
DEFAULT_WARMUP_INCREMENT = 5


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in (
        "id",
        "workspace_id",
        "campaign_id",
        "sequence_id",
        "lead_id",
        "mailbox_id",
        "enrollment_id",
    ):
        if out.get(key) is not None:
            out[key] = str(out[key])
    # Secrets never leave this module in readable form; callers that need them use
    # smtp_credentials() explicitly.
    out.pop("smtp_password_encrypted", None)
    out.pop("oauth_refresh_token_encrypted", None)
    out.pop("oauth_client_secret_encrypted", None)
    out.pop("oauth_access_token_encrypted", None)
    return out


# ─── Mailboxes ───────────────────────────────────────────────────────────────


async def create_mailbox(
    workspace_id: str,
    *,
    email: str,
    display_name: str,
    smtp_host: str,
    smtp_port: int,
    smtp_username: str,
    smtp_password: str,
    imap_host: str = "",
    imap_port: int = 993,
    daily_cap: int = 40,
    start_warmup: bool = True,
    warmup_daily_increment: int = DEFAULT_WARMUP_INCREMENT,
) -> dict[str, Any]:
    row = await db.fetchrow(
        """
        INSERT INTO mailboxes
            (workspace_id, provider, email, display_name, smtp_host, smtp_port,
             smtp_username, smtp_password_encrypted, imap_host, imap_port, daily_cap,
             warmup_started_at, warmup_daily_increment)
        VALUES ($1, 'smtp', $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        ON CONFLICT (workspace_id, email) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            smtp_host = EXCLUDED.smtp_host,
            smtp_port = EXCLUDED.smtp_port,
            smtp_username = EXCLUDED.smtp_username,
            smtp_password_encrypted = EXCLUDED.smtp_password_encrypted,
            imap_host = EXCLUDED.imap_host,
            imap_port = EXCLUDED.imap_port,
            daily_cap = EXCLUDED.daily_cap,
            warmup_daily_increment = EXCLUDED.warmup_daily_increment,
            status = 'active',
            last_error = ''
        RETURNING *
        """,
        workspace_id,
        email.strip().lower(),
        display_name,
        smtp_host.strip(),
        smtp_port,
        smtp_username.strip() or email.strip().lower(),
        encrypt(smtp_password),
        imap_host.strip(),
        imap_port,
        daily_cap,
        datetime.now(UTC) if start_warmup else None,
        warmup_daily_increment,
    )
    assert row is not None  # INSERT ... RETURNING always yields the row
    # Same shape as the list, so the row a client gets back from connecting carries
    # `remaining_today` and `warmup_days` like every other mailbox it will ever render.
    return await get_mailbox(str(row["id"]))


async def create_google_mailbox(
    workspace_id: str,
    *,
    email: str,
    display_name: str,
    client_id: str,
    client_secret: str,
    daily_cap: int = 40,
    start_warmup: bool = True,
    warmup_daily_increment: int = DEFAULT_WARMUP_INCREMENT,
) -> dict[str, Any]:
    """The row a Google consent flow will complete, written before the redirect.

    Created up front so the callback carries nothing but an opaque mailbox id: the client
    secret never travels through a browser URL, and an abandoned consent leaves a visible
    paused mailbox rather than nothing at all. Reconnecting an existing mailbox drops the
    old tokens, because consent granted to a previous OAuth client says nothing about this
    one.
    """
    row = await db.fetchrow(
        """
        INSERT INTO mailboxes
            (workspace_id, provider, email, display_name, smtp_host, smtp_port,
             smtp_username, imap_host, imap_port, daily_cap, warmup_started_at,
             warmup_daily_increment, oauth_client_id, oauth_client_secret_encrypted,
             status, last_error)
        VALUES ($1, 'gmail', $2, $3, $4, $5, $2, $6, $7, $8, $9, $10, $11, $12,
                'paused', 'Waiting for Google authorisation.')
        ON CONFLICT (workspace_id, email) DO UPDATE SET
            provider = 'gmail',
            display_name = EXCLUDED.display_name,
            smtp_host = EXCLUDED.smtp_host,
            smtp_port = EXCLUDED.smtp_port,
            smtp_username = EXCLUDED.smtp_username,
            imap_host = EXCLUDED.imap_host,
            imap_port = EXCLUDED.imap_port,
            daily_cap = EXCLUDED.daily_cap,
            warmup_daily_increment = EXCLUDED.warmup_daily_increment,
            oauth_client_id = EXCLUDED.oauth_client_id,
            oauth_client_secret_encrypted = EXCLUDED.oauth_client_secret_encrypted,
            oauth_refresh_token_encrypted = '',
            oauth_access_token_encrypted = '',
            oauth_expires_at = NULL,
            status = 'paused',
            last_error = 'Waiting for Google authorisation.'
        RETURNING *
        """,
        workspace_id,
        email.strip().lower(),
        display_name,
        google_oauth.SMTP_HOST,
        google_oauth.SMTP_PORT,
        google_oauth.IMAP_HOST,
        google_oauth.IMAP_PORT,
        daily_cap,
        datetime.now(UTC) if start_warmup else None,
        warmup_daily_increment,
        client_id.strip(),
        encrypt(client_secret),
    )
    return _clean(row)


async def google_oauth_client(mailbox_id: str) -> dict[str, str]:
    """The decrypted client credentials for one mailbox. Only the OAuth flow calls this."""
    row = await db.fetchrow(
        "SELECT oauth_client_id, oauth_client_secret_encrypted FROM mailboxes WHERE id = $1",
        mailbox_id,
    )
    if row is None:
        raise NotFound(f"Mailbox {mailbox_id} not found")
    return {
        "client_id": row["oauth_client_id"],
        "client_secret": decrypt(row["oauth_client_secret_encrypted"]),
    }


async def complete_google_oauth(
    mailbox_id: str, *, refresh_token: str, access_token: str, expires_at: datetime
) -> dict[str, Any]:
    """Store the granted tokens and let the mailbox start sending."""
    row = await db.fetchrow(
        """
        UPDATE mailboxes
           SET oauth_refresh_token_encrypted = $2,
               oauth_access_token_encrypted = $3,
               oauth_expires_at = $4,
               status = 'active',
               last_error = '',
               imap_last_error = '',
               verified_at = now()
         WHERE id = $1
        RETURNING *
        """,
        mailbox_id,
        encrypt(refresh_token),
        encrypt(access_token),
        expires_at,
    )
    if row is None:
        raise NotFound(f"Mailbox {mailbox_id} not found")
    return _clean(row)


async def _google_access_token(row: Any) -> str:
    """A usable access token, refreshing and caching it when the stored one has aged out.

    Cached in the row rather than refreshed per send: a campaign step and an inbox tick two
    minutes apart would otherwise pay a Google round trip each, and Google rate-limits
    refreshes far below the rate this worker can ask for them.
    """
    cached = decrypt(row["oauth_access_token_encrypted"])
    expires_at = row["oauth_expires_at"]
    if cached and expires_at is not None and expires_at > datetime.now(UTC):
        return cached

    tokens = await google_oauth.refresh_access_token(
        client_id=row["oauth_client_id"],
        client_secret=decrypt(row["oauth_client_secret_encrypted"]),
        refresh_token=decrypt(row["oauth_refresh_token_encrypted"]),
    )
    await db.execute(
        "UPDATE mailboxes SET oauth_access_token_encrypted = $2, oauth_expires_at = $3"
        " WHERE id = $1",
        row["id"],
        encrypt(tokens.access_token),
        tokens.expires_at,
    )
    return tokens.access_token


# A mailbox row plus today's budget, which is what every screen wants to show. Shared by
# the list, the single fetch and update_mailbox, so a PATCH or a create response has the
# same shape as the GET.
_MAILBOX_WITH_BUDGET = """
    SELECT *, mailbox_remaining_today(id) AS remaining_today,
           -- Which day of the ramp today is: days already sent, plus today when today has
           -- not sent yet. Mirrors mailbox_daily_allowance so the sidebar and the send
           -- guard cannot disagree.
           CASE WHEN warmup_started_at IS NOT NULL
                THEN GREATEST(1, warmup_days_sent + CASE
                       WHEN sends_today_on IS DISTINCT FROM CURRENT_DATE THEN 1 ELSE 0
                     END)
                END AS warmup_days
    FROM mailboxes
"""


async def list_mailboxes(workspace_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        f"{_MAILBOX_WITH_BUDGET} WHERE workspace_id = $1 ORDER BY created_at",
        workspace_id,
    )
    return [_clean(r) for r in rows]


async def get_mailbox(mailbox_id: str) -> dict[str, Any]:
    row = await db.fetchrow(f"{_MAILBOX_WITH_BUDGET} WHERE id = $1", mailbox_id)
    if row is None:
        raise NotFound(f"Mailbox {mailbox_id} not found")
    return _clean(row)


async def smtp_credentials(mailbox_id: str) -> dict[str, Any]:
    """Decrypted credentials for one mailbox. Only the sender and the inbox reader call this.

    Returns the same shape for both connection kinds, so nothing downstream branches on
    how a mailbox was connected: an app-password mailbox carries a password and an empty
    access token, a Google mailbox the reverse.
    """
    row = await db.fetchrow("SELECT * FROM mailboxes WHERE id = $1", mailbox_id)
    if row is None:
        raise NotFound(f"Mailbox {mailbox_id} not found")

    credentials = {
        "email": row["email"],
        "display_name": row["display_name"],
        "host": row["smtp_host"],
        "port": row["smtp_port"],
        "username": row["smtp_username"],
        "use_tls": row["smtp_use_tls"],
    }
    if row["provider"] == "gmail" and row["oauth_refresh_token_encrypted"]:
        return {**credentials, "password": "", "access_token": await _google_access_token(row)}
    return {
        **credentials,
        "password": decrypt(row["smtp_password_encrypted"]),
        "access_token": "",
    }


async def mailboxes_with_imap() -> list[dict[str, Any]]:
    """Every active mailbox that can be read for replies, across all workspaces."""
    rows = await db.fetch(
        "SELECT * FROM mailboxes WHERE status = 'active' AND imap_host <> '' ORDER BY created_at"
    )
    return [_clean(r) for r in rows]


async def record_imap_sync(
    mailbox_id: str, *, last_uid: int | None = None, error: str = ""
) -> None:
    """Bookkeeping after a read. The UID only ever moves up; an error keeps the old stamp."""
    await db.execute(
        """
        UPDATE mailboxes
           SET imap_last_uid = GREATEST(imap_last_uid, coalesce($2, imap_last_uid)),
               imap_synced_at = CASE WHEN $3 = '' THEN now() ELSE imap_synced_at END,
               imap_last_error = $3
         WHERE id = $1
        """,
        mailbox_id,
        last_uid,
        error[:1000],
    )


async def default_mailbox(workspace_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        "SELECT * FROM mailboxes WHERE workspace_id = $1 AND status = 'active'"
        " ORDER BY created_at LIMIT 1",
        workspace_id,
    )
    return _clean(row) if row else None


async def claim_send_slot(mailbox_id: str) -> bool:
    """Take one send from today's budget. False when the cap is reached."""
    return bool(await db.fetchval("SELECT mailbox_claim_send($1)", mailbox_id))


async def release_send_slot(mailbox_id: str) -> bool:
    """Return a slot when processing failed before SMTP was contacted.

    Releasing the only send of the day also gives back the warm-up day it started, because
    the ramp counts days that actually delivered mail. Without this, a mailbox whose first
    attempt each morning fails would climb its ramp on nothing.
    """
    released = await db.fetchval(
        """
        UPDATE mailboxes
           SET sends_today = sends_today - 1,
               warmup_days_sent = CASE
                 WHEN sends_today = 1 AND warmup_started_at IS NOT NULL
                 THEN GREATEST(0, warmup_days_sent - 1)
                 ELSE warmup_days_sent
               END
         WHERE id = $1
           AND sends_today_on = CURRENT_DATE
           AND sends_today > 0
        RETURNING true
        """,
        mailbox_id,
    )
    return bool(released)


async def set_mailbox_status(mailbox_id: str, status: str, error: str = "") -> None:
    await db.execute(
        "UPDATE mailboxes SET status = $2, last_error = $3 WHERE id = $1",
        mailbox_id,
        status,
        error[:1000],
    )


async def update_mailbox(
    mailbox_id: str,
    *,
    display_name: str | None = None,
    daily_cap: int | None = None,
    warmup_daily_increment: int | None = None,
    warmup: bool | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Change a connected mailbox's sending controls. Only the fields given are touched.

    Deliberately not the credentials: those are verified by logging in before they are
    stored, so changing them is reconnecting the mailbox, not editing it.

    Turning warm-up on starts a fresh ramp only when one is not already running, so saving
    the form twice cannot send a mailbox back to day one. Turning it off and on again does
    reset the counter, because a mailbox that finished a ramp and then wants another one is
    asking to build reputation from the start.
    """
    assignments: list[str] = []
    values: list[Any] = [mailbox_id]

    def add(expression: str, *params: Any) -> None:
        """Append one SET clause, numbering its placeholders from the values so far."""
        start = len(values)
        assignments.append(expression.format(*(f"${start + i + 1}" for i in range(len(params)))))
        values.extend(params)

    if display_name is not None:
        add("display_name = {0}", display_name)
    if daily_cap is not None:
        add("daily_cap = {0}", daily_cap)
    if warmup_daily_increment is not None:
        add("warmup_daily_increment = {0}", warmup_daily_increment)
    if warmup is True:
        add("warmup_started_at = COALESCE(warmup_started_at, {0})", datetime.now(UTC))
        assignments.append(
            "warmup_days_sent = CASE WHEN warmup_started_at IS NULL THEN 0"
            " ELSE warmup_days_sent END"
        )
    elif warmup is False:
        assignments.append("warmup_started_at = NULL")
    if status is not None:
        # Clearing the error alongside is what makes this the "try again" control after a
        # bad password or a revoked token: a stale red line under a working mailbox reads
        # as a failure that never went away.
        add("status = {0}", status)
        # Compares the placeholder, not the column: every SET expression reads the row as
        # it was before the update, so `status` here would still be the old one.
        assignments.append(
            f"last_error = CASE WHEN ${len(values)} = 'active' THEN '' ELSE last_error END"
        )

    if assignments:
        await db.execute(
            f"UPDATE mailboxes SET {', '.join(assignments)} WHERE id = $1",  # noqa: S608
            *values,
        )

    row = await db.fetchrow(f"{_MAILBOX_WITH_BUDGET} WHERE id = $1", mailbox_id)
    if row is None:
        raise NotFound(f"Mailbox {mailbox_id} not found")
    return _clean(row)


# ─── Sequences ───────────────────────────────────────────────────────────────


async def upsert_sequence(
    *, workspace_id: str, campaign_id: str, node_id: str, steps: list[dict[str, Any]]
) -> str:
    """Create or replace the sequence belonging to an enroll_sequence node."""
    async with db.transaction() as conn:
        sequence_id = await conn.fetchval(
            """
            INSERT INTO sequences (workspace_id, campaign_id, node_id, name)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (campaign_id, node_id) DO UPDATE SET name = EXCLUDED.name
            RETURNING id
            """,
            workspace_id,
            campaign_id,
            node_id,
            f"Sequence ({node_id})",
        )

        # Steps are owned wholly by the blueprint, so they are rewritten rather than merged.
        await conn.execute("DELETE FROM sequence_steps WHERE sequence_id = $1", sequence_id)
        for index, step in enumerate(steps, start=1):
            await conn.execute(
                """
                INSERT INTO sequence_steps
                    (sequence_id, step_number, label, delay_days, prompt, subject_hint)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                sequence_id,
                index,
                str(step.get("label") or f"Step {index}"),
                int(step.get("delay_days") or 0),
                str(step.get("prompt") or ""),
                str(step.get("subject_hint") or ""),
            )

    return str(sequence_id)


async def get_steps(sequence_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT * FROM sequence_steps WHERE sequence_id = $1 ORDER BY step_number", sequence_id
    )
    return [_clean(r) for r in rows]


async def attach_mailbox(sequence_id: str, mailbox_id: str) -> None:
    await db.execute("UPDATE sequences SET mailbox_id = $2 WHERE id = $1", sequence_id, mailbox_id)


# ─── Enrolments ──────────────────────────────────────────────────────────────


async def enrol(
    *, workspace_id: str, sequence_id: str, lead_id: str, status: str = "active"
) -> str:
    """Add a lead to a sequence, due immediately for its first step.

    `status="paused"` enrols without arming: the send loop only claims enrolments that are
    'active', so a paused one sits there until someone releases it. That is what makes a
    campaign safe to run end to end before you have read a single draft -- the pipeline
    still finds, researches and enrols, and nothing leaves the building.
    """
    row = await db.fetchrow(
        """
        INSERT INTO enrollments (workspace_id, sequence_id, lead_id, next_run_at, status)
        VALUES ($1, $2, $3, now(), $4)
        ON CONFLICT (sequence_id, lead_id) DO NOTHING
        RETURNING id
        """,
        workspace_id,
        sequence_id,
        lead_id,
        status,
    )
    if row:
        return str(row["id"])
    existing = await db.fetchval(
        "SELECT id FROM enrollments WHERE sequence_id = $1 AND lead_id = $2",
        sequence_id,
        lead_id,
    )
    return str(existing)


async def release_paused(campaign_id: str) -> int:
    """Arm every held enrolment for a campaign. Returns how many were released.

    Deliberately explicit and campaign-scoped: starting to send is the one irreversible
    step in the product, so it is an action someone takes rather than a state the pipeline
    drifts into.
    """
    return len(await release_held(campaign_id, None))


async def release_held(campaign_id: str, lead_ids: list[str] | None) -> list[str]:
    """Arm the held enrolments of these leads (every held one for None). Returns lead ids.

    The campaign and status guards are the whole safety of a review: an id from another
    campaign, or a person already declined or already sending, matches no row and so
    releases nothing, whatever the request says.
    """
    # fetch, not fetchval: RETURNING through fetchval hands back the first row only, so a
    # release of forty enrolments once cheerfully reported one.
    rows = await db.fetch(
        """
        UPDATE enrollments e
           SET status = 'active', next_run_at = now(), stopped_reason = '',
               updated_at = now()
          FROM sequences s
         WHERE e.sequence_id = s.id
           AND s.campaign_id = $1
           AND e.status = 'paused'
           AND ($2::uuid[] IS NULL OR e.lead_id = ANY($2::uuid[]))
        RETURNING e.lead_id
        """,
        campaign_id,
        lead_ids,
    )
    return [str(row["lead_id"]) for row in rows]


async def decline_held(campaign_id: str, lead_ids: list[str]) -> list[str]:
    """Take held people out of a campaign's sequence before anything is sent to them.

    'declined' is terminal: nothing re-arms it (`release_held` only touches 'paused'), and
    a re-run of the campaign drops them rather than enrolling them again. Returns the lead
    ids actually declined, which is fewer than asked for when some were not held.
    """
    if not lead_ids:
        return []
    rows = await db.fetch(
        """
        UPDATE enrollments e
           SET status = 'declined', stopped_reason = 'Declined before sending',
               updated_at = now()
          FROM sequences s
         WHERE e.sequence_id = s.id
           AND s.campaign_id = $1
           AND e.status = 'paused'
           AND e.lead_id = ANY($2::uuid[])
        RETURNING e.lead_id
        """,
        campaign_id,
        lead_ids,
    )
    return [str(row["lead_id"]) for row in rows]


async def declined_leads(sequence_id: str) -> set[str]:
    """Who a person already declined in this sequence, so a re-run does not offer them again."""
    rows = await db.fetch(
        "SELECT lead_id FROM enrollments WHERE sequence_id = $1 AND status = 'declined'",
        sequence_id,
    )
    return {str(row["lead_id"]) for row in rows}


async def held_for_review(campaign_id: str) -> list[dict[str, Any]]:
    """Everyone a run enrolled that nobody has approved yet, in the order they were found.

    The lead row comes along because the reviewer decides on a person: who, where, and at
    which address. `current_step` and `stopped_reason` tell a first email that has not gone
    out apart from a sequence that stopped partway, which the send loop also parks here.
    """
    rows = await db.fetch(
        """
        SELECT l.id, l.external_key, l.email, l.stage, l.score, l.data, l.created_at,
               s.node_id, e.current_step, e.stopped_reason
          FROM enrollments e
          JOIN sequences s ON s.id = e.sequence_id
          JOIN leads l ON l.id = e.lead_id
         WHERE s.campaign_id = $1 AND e.status = 'paused'
         ORDER BY e.created_at, l.id
        """,
        campaign_id,
    )
    return [_clean(row) for row in rows]


async def held_by_node(campaign_id: str) -> dict[str, int]:
    """How many people each sequence step is holding for a yes, keyed by node id."""
    rows = await db.fetch(
        """
        SELECT s.node_id, count(*) AS held
          FROM enrollments e
          JOIN sequences s ON s.id = e.sequence_id
         WHERE s.campaign_id = $1 AND e.status = 'paused'
         GROUP BY s.node_id
        """,
        campaign_id,
    )
    return {row["node_id"]: int(row["held"]) for row in rows}


async def steps_by_node(campaign_id: str) -> dict[str, list[dict[str, Any]]]:
    """Each sequence's steps, keyed by node id: what an approved person goes on to receive."""
    rows = await db.fetch(
        """
        SELECT s.node_id, st.step_number, st.label, st.delay_days
          FROM sequences s
          JOIN sequence_steps st ON st.sequence_id = s.id
         WHERE s.campaign_id = $1
         ORDER BY s.node_id, st.step_number
        """,
        campaign_id,
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["node_id"], []).append(
            {
                "step_number": int(row["step_number"]),
                "label": row["label"],
                "delay_days": int(row["delay_days"]),
            }
        )
    return out


async def enrollment_counts(campaign_id: str) -> dict[str, int]:
    """Every sending lifecycle state for a campaign.

    A paused-only count cannot distinguish an empty campaign from one already sending or
    one that has finished. The preview panel needs the full state before it can offer an
    honest action.
    """
    row = await db.fetchrow(
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE e.status = 'active')       AS active,
               count(*) FILTER (WHERE e.status = 'paused')       AS paused,
               count(*) FILTER (WHERE e.status = 'completed')    AS completed,
               count(*) FILTER (WHERE e.status = 'replied')      AS replied,
               count(*) FILTER (WHERE e.status = 'bounced')      AS bounced,
               count(*) FILTER (WHERE e.status = 'unsubscribed') AS unsubscribed,
               count(*) FILTER (WHERE e.status = 'failed')       AS failed,
               count(*) FILTER (WHERE e.status = 'declined')     AS declined
        FROM enrollments e
          JOIN sequences s ON s.id = e.sequence_id
         WHERE s.campaign_id = $1
        """,
        campaign_id,
    )
    keys = (
        "total",
        "active",
        "paused",
        "completed",
        "replied",
        "bounced",
        "unsubscribed",
        "failed",
        "declined",
    )
    return {key: int((row or {}).get(key) or 0) for key in keys}


async def paused_count(campaign_id: str) -> int:
    """Compatibility helper for callers that only need the held count."""
    return (await enrollment_counts(campaign_id))["paused"]


async def restart_completed(campaign_id: str) -> int:
    """Restart a wholly completed campaign's enrolments from their first step.

    Replied, bounced and unsubscribed recipients are deliberately ineligible. Requiring
    every enrolment to be completed prevents a crafted request from duplicating mail while
    another part of the sequence is still live. A declined person was never part of the
    sequence, so they neither block a restart nor join one.
    """
    restarted = await db.fetchval(
        """
        WITH restarted AS (
            UPDATE enrollments e
               SET status = 'active', current_step = 0, next_run_at = now(),
                   stopped_reason = '', updated_at = now()
              FROM sequences s
             WHERE e.sequence_id = s.id
               AND s.campaign_id = $1
               AND e.status = 'completed'
               AND NOT EXISTS (
                   SELECT 1
                     FROM enrollments other
                     JOIN sequences other_sequence ON other_sequence.id = other.sequence_id
                    WHERE other_sequence.campaign_id = $1
                      AND other.status NOT IN ('completed', 'declined')
               )
            RETURNING e.id
        )
        SELECT count(*) FROM restarted
        """,
        campaign_id,
    )
    return int(restarted or 0)


async def claim_due_enrollments(limit: int = 25) -> list[dict[str, Any]]:
    """Take the enrolments whose next step is due.

    SKIP LOCKED again, and next_run_at is pushed forward as part of the claim so a slow
    send cannot let a second scheduler pass pick up the same enrolment and send twice.
    """
    rows = await db.fetch(
        """
        UPDATE enrollments
        SET next_run_at = now() + interval '10 minutes', stopped_reason = ''
        WHERE id IN (
            SELECT id FROM enrollments
            WHERE status = 'active' AND next_run_at <= now()
            ORDER BY next_run_at
            FOR UPDATE SKIP LOCKED
            LIMIT $1
        )
        RETURNING *
        """,
        limit,
    )
    return [_clean(r) for r in rows]


async def advance(enrollment_id: str, *, step_number: int, delay_days: int) -> None:
    await db.execute(
        """
        UPDATE enrollments
        SET current_step = $2, next_run_at = now() + make_interval(days => $3),
            stopped_reason = ''
        WHERE id = $1
        """,
        enrollment_id,
        step_number,
        delay_days,
    )


async def finish(enrollment_id: str, status: str, reason: str = "") -> None:
    await db.execute(
        "UPDATE enrollments SET status = $2, stopped_reason = $3 WHERE id = $1",
        enrollment_id,
        status,
        reason[:500],
    )


async def reschedule(enrollment_id: str, *, minutes: int, reason: str = "") -> None:
    """Push an enrolment out without consuming a step, preserving why it is waiting."""
    if reason and reason not in WAIT_REASONS:
        raise ValueError(f"Unknown enrollment wait reason: {reason}")
    await db.execute(
        "UPDATE enrollments SET next_run_at = now() + make_interval(mins => $2),"
        " stopped_reason = $3 WHERE id = $1",
        enrollment_id,
        minutes,
        reason,
    )


# ─── Messages and suppression ────────────────────────────────────────────────


async def record_message(
    *,
    workspace_id: str,
    campaign_id: str,
    enrollment_id: str,
    lead_id: str,
    mailbox_id: str,
    step_number: int,
    to_email: str,
    from_email: str,
    subject: str,
    body_html: str,
    message_id: str,
    in_reply_to: str = "",
    thread_id: str = "",
    status: str = "sent",
    error: str = "",
    unsubscribe_token: str = "",
) -> str:
    row = await db.fetchrow(
        """
        INSERT INTO messages
            (workspace_id, campaign_id, enrollment_id, lead_id, mailbox_id, step_number,
             to_email, from_email, subject, body_html, message_id, in_reply_to, thread_id,
             status, error, unsubscribe_token, sent_at)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,
                CASE WHEN $14 = 'sent' THEN now() ELSE NULL END)
        RETURNING id
        """,
        workspace_id,
        campaign_id,
        enrollment_id,
        lead_id,
        mailbox_id,
        step_number,
        to_email,
        from_email,
        subject,
        body_html,
        message_id,
        in_reply_to,
        thread_id,
        status,
        error[:2000],
        unsubscribe_token,
    )
    return str(row["id"])


async def thread_for(enrollment_id: str) -> dict[str, str]:
    """The first message of the current send cycle, so follow-ups stay in its thread."""
    row = await db.fetchrow(
        "SELECT message_id, thread_id, subject FROM messages"
        " WHERE enrollment_id = $1 AND direction = 'outbound' AND status = 'sent'"
        " AND step_number = 1 ORDER BY created_at DESC LIMIT 1",
        enrollment_id,
    )
    if not row:
        return {}
    return {
        "message_id": row["message_id"],
        "thread_id": row["thread_id"],
        "subject": row["subject"],
    }


async def opening_subjects(campaign_id: str, *, limit: int = 12) -> list[str]:
    """First-email subjects this campaign already sent, newest first, distinct.

    The writer is shown these and a draft too close to one is sent back, which is what
    stops a campaign's subjects converging on one line with the company name swapped.
    """
    rows = await db.fetch(
        """
        SELECT subject FROM (
            SELECT subject, max(created_at) AS latest
              FROM messages
             WHERE campaign_id = $1 AND direction = 'outbound' AND step_number = 1
               AND status = 'sent' AND subject <> ''
             GROUP BY subject
        ) s
        ORDER BY latest DESC
        LIMIT $2
        """,
        campaign_id,
        limit,
    )
    return [str(r["subject"]) for r in rows]


async def is_suppressed(workspace_id: str, email: str) -> bool:
    return bool(await db.fetchval("SELECT is_suppressed($1, $2)", workspace_id, email))


async def suppress(
    workspace_id: str, *, email: str = "", domain: str = "", reason: str = "manual", note: str = ""
) -> None:
    await db.execute(
        """
        INSERT INTO suppressions (workspace_id, email, domain, reason, note)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT DO NOTHING
        """,
        workspace_id,
        email.strip().lower(),
        domain.strip().lower(),
        reason,
        note,
    )


async def list_suppressions(workspace_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT id, email, domain, reason, note, created_at FROM suppressions"
        " WHERE workspace_id = $1 ORDER BY created_at DESC LIMIT $2",
        workspace_id,
        limit,
    )
    return [_clean(r) for r in rows]


async def delete_suppression(workspace_id: str, suppression_id: str) -> None:
    """Remove one entry. Scoped by workspace so an id from another tenant is a 404."""
    deleted = await db.execute(
        "DELETE FROM suppressions WHERE workspace_id = $1 AND id = $2",
        workspace_id,
        suppression_id,
    )
    if deleted == "DELETE 0":
        raise NotFound("That suppression is not in this workspace.")


async def find_by_unsubscribe_token(token: str) -> dict[str, Any] | None:
    row = await db.fetchrow("SELECT * FROM messages WHERE unsubscribe_token = $1", token)
    return _clean(row) if row else None


def new_unsubscribe_token() -> str:
    return secrets.token_urlsafe(24)


def next_due(delay_days: int) -> datetime:
    return datetime.now(UTC) + timedelta(days=delay_days)
