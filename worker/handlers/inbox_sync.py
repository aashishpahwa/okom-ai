"""Read replies from every connected mailbox.

A self-rescheduling tick, in the shape of the send scheduler: each run reads what is new
in every active mailbox that has an IMAP host, records the messages that answer something
a campaign sent, and queues classification for each. Mail that matches no campaign is
ignored, so a customer's newsletters never reach the inbox screen or cost a credit.

Reading is by IMAP UID, so nothing in the customer's mailbox is marked read and a message
they opened on their phone still arrives here. The UID high-water mark is stored on the
mailbox row; a crash between reading and recording re-reads the same messages, and the
Message-ID dedupe in `record_inbound` makes that harmless.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from core import db
from core.errors import ProviderError
from core.mail import imap
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import replies as replies_repo
from core.repositories import sequences as sequences_repo

log = structlog.get_logger(__name__)

TICK = "inbox.sync"
TICK_INTERVAL_SECONDS = 120

Fetcher = Callable[..., Awaitable[list[imap.RawMessage]]]


@handler(TICK)
async def inbox_sync_tick(job: Job) -> dict[str, object]:
    mailboxes = await sequences_repo.mailboxes_with_imap()
    recorded = 0
    failed = 0
    for mailbox in mailboxes:
        try:
            recorded += await sync_mailbox(mailbox)
        except Exception as exc:  # noqa: BLE001 - one bad mailbox must not stop the rest
            # Anything, not only a ProviderError: a credential that no longer decrypts
            # (ENCRYPTION_KEY rotated) used to escape the loop, kill the tick, and stop
            # replies being read for every mailbox after it, with nothing on the card.
            failed += 1
            await sequences_repo.record_imap_sync(mailbox["id"], error=str(exc))
            log.warning(
                "inbox.sync_failed",
                mailbox=mailbox["email"],
                error=str(exc),
                exc_info=not isinstance(exc, ProviderError),
            )

    await _schedule_next_tick(TICK_INTERVAL_SECONDS)
    return {"mailboxes": len(mailboxes), "recorded": recorded, "failed": failed}


async def sync_mailbox(mailbox: dict[str, Any], *, fetch: Fetcher | None = None) -> int:
    """Read one mailbox. Returns how many campaign replies were recorded.

    `fetch` is the IMAP call, replaceable in tests so the recording logic runs against
    real rows without a mail server.
    """
    credentials = await sequences_repo.smtp_credentials(mailbox["id"])
    fetched = await (fetch or imap.fetch_new)(
        {
            "host": mailbox["imap_host"],
            "port": int(mailbox.get("imap_port") or 993),
            "username": credentials["username"],
            "password": credentials["password"],
        },
        after_uid=int(mailbox.get("imap_last_uid") or 0),
    )

    own_address = str(mailbox["email"]).lower()
    recorded = 0
    highest = 0
    for item in fetched:
        highest = max(highest, item.uid)
        parsed = imap.parse_message(item.raw)
        if not parsed.from_email or parsed.from_email == own_address:
            continue
        row = await replies_repo.record_inbound(
            workspace_id=mailbox["workspace_id"],
            from_email=parsed.from_email,
            to_email=parsed.to_email or own_address,
            subject=parsed.subject,
            body_html=parsed.body_html,
            message_id=parsed.message_id,
            in_reply_to=parsed.in_reply_to,
            references=parsed.references,
            require_match=True,
        )
        if row is not None and not row.get("duplicate"):
            recorded += 1

    await sequences_repo.record_imap_sync(
        mailbox["id"], last_uid=highest if highest else None, error=""
    )
    if recorded:
        log.info("inbox.synced", mailbox=own_address, recorded=recorded, read=len(fetched))
    return recorded


async def _schedule_next_tick(delay_seconds: float) -> None:
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    bucket = int(due.timestamp() // 60)
    await queue.enqueue(TICK, {}, run_at=due, dedupe_key=f"{TICK}:{bucket}")


async def ensure_sync_scheduled() -> None:
    """Keep the loop alive across restarts and lost ticks, like the send scheduler."""
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')", TICK
    )
    if int(pending or 0) == 0:
        await _schedule_next_tick(5)
