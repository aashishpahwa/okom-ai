"""Reading replies from a mailbox.

Parsing runs on a bare checkout. The sync itself runs against Postgres with the IMAP call
replaced by a canned list, so what is proved is the part that matters: only mail that
answers a campaign is recorded, each reply is recorded once, and the mailbox remembers
where it got to.
"""

from __future__ import annotations

from email.message import EmailMessage
from typing import Any

from core.mail import imap
from tests.conftest import requires_db


def _raw(
    *,
    from_addr: str,
    to_addr: str = "sam@okom.ai",
    subject: str = "Re: Quick question",
    message_id: str = "<r1@acme.com>",
    in_reply_to: str = "",
    html: str | None = None,
    text: str = "Sure, tell me more.\n\nDana",
) -> bytes:
    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = to_addr
    message["Subject"] = subject
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    message.set_content(text)
    if html is not None:
        message.add_alternative(html, subtype="html")
    return bytes(message)


# ─── Parsing (no DB) ─────────────────────────────────────────────────────────


def test_html_alternative_wins_and_headers_are_normalised() -> None:
    parsed = imap.parse_message(
        _raw(
            from_addr="Dana Reed <Dana@Acme.com>",
            in_reply_to="<orig@okom.ai>",
            html="<p>Sure, <b>tell me more</b>.</p>",
        )
    )
    assert parsed.from_email == "dana@acme.com"
    assert parsed.to_email == "sam@okom.ai"
    assert parsed.subject == "Re: Quick question"
    assert parsed.message_id == "<r1@acme.com>"
    assert parsed.in_reply_to == "<orig@okom.ai>"
    assert parsed.references == "<orig@okom.ai>"
    assert "tell me more" in parsed.body_html


def test_plain_text_becomes_paragraphs_and_is_escaped() -> None:
    parsed = imap.parse_message(_raw(from_addr="dana@acme.com", text="Sure <3\n\nDana"))
    assert parsed.body_html == "<p>Sure &lt;3</p><p>Dana</p>"


def test_garbage_bytes_still_yield_a_message() -> None:
    parsed = imap.parse_message(b"\xff\xfenot an email at all")
    assert parsed.from_email == ""
    assert parsed.subject == ""


# ─── Sync (DB) ───────────────────────────────────────────────────────────────


async def seed(workspace: dict) -> dict[str, Any]:
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    campaign = await campaigns_repo.create(workspace["id"], "Demo", "Book demos.")
    mailbox = await sequences_repo.create_mailbox(
        workspace["id"],
        email="sam@okom.ai",
        display_name="Sam",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="sam@okom.ai",
        smtp_password="secret",
        imap_host="imap.example.com",
        daily_cap=10,
        start_warmup=False,
    )
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_id = (
        await leads_repo.upsert_many(
            workspace["id"],
            campaign["id"],
            [{"external_key": "acme.com", "email": "dana@acme.com"}],
        )
    )[0]
    enrollment_id = await sequences_repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_id
    )
    await sequences_repo.record_message(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        enrollment_id=enrollment_id,
        lead_id=lead_id,
        mailbox_id=mailbox["id"],
        step_number=1,
        to_email="dana@acme.com",
        from_email="sam@okom.ai",
        subject="Quick question",
        body_html="<p>Hi Dana</p>",
        message_id="<orig@okom.ai>",
        thread_id="<orig@okom.ai>",
    )
    return {"mailbox": mailbox, "lead_id": lead_id, "campaign_id": campaign["id"]}


def _fetcher(items: list[imap.RawMessage]):  # noqa: ANN202
    calls: list[dict[str, Any]] = []

    async def fetch(credentials: dict, *, after_uid: int, **_: Any) -> list[imap.RawMessage]:
        calls.append({"credentials": credentials, "after_uid": after_uid})
        return [item for item in items if item.uid > after_uid]

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


@requires_db
async def test_only_campaign_replies_are_recorded_and_the_uid_advances(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import sequences as sequences_repo
    from worker.handlers.inbox_sync import sync_mailbox

    seeded = await seed(workspace)
    items = [
        # A newsletter that has nothing to do with any campaign.
        imap.RawMessage(
            uid=11,
            raw=_raw(
                from_addr="news@saasweekly.test",
                subject="This week in SaaS",
                message_id="<n1@saasweekly.test>",
            ),
        ),
        # Dana's reply, threaded on the email we sent.
        imap.RawMessage(
            uid=12,
            raw=_raw(from_addr="dana@acme.com", in_reply_to="<orig@okom.ai>"),
        ),
        # Something we sent ourselves, which IMAP can surface in INBOX at some providers.
        imap.RawMessage(
            uid=13,
            raw=_raw(from_addr="sam@okom.ai", to_addr="dana@acme.com", message_id="<own@okom.ai>"),
        ),
    ]
    fetch = _fetcher(items)

    recorded = await sync_mailbox(seeded["mailbox"], fetch=fetch)

    assert recorded == 1
    assert fetch.calls[0]["after_uid"] == 0
    assert fetch.calls[0]["credentials"]["host"] == "imap.example.com"
    assert fetch.calls[0]["credentials"]["password"] == "secret"

    inbound = await db.fetch("SELECT * FROM messages WHERE direction = 'inbound'")
    assert [row["from_email"] for row in inbound] == ["dana@acme.com"]
    assert str(inbound[0]["lead_id"]) == seeded["lead_id"]
    assert str(inbound[0]["campaign_id"]) == seeded["campaign_id"]
    assert await db.fetchval("SELECT count(*) FROM jobs WHERE kind = 'reply.process'") == 1

    mailbox = await sequences_repo.get_mailbox(seeded["mailbox"]["id"])
    assert mailbox["imap_last_uid"] == 13
    assert mailbox["imap_synced_at"] is not None
    assert mailbox["imap_last_error"] == ""

    # The next read starts above the high-water mark and records nothing new.
    again = await sync_mailbox(mailbox, fetch=fetch)
    assert again == 0
    assert fetch.calls[1]["after_uid"] == 13
    assert await db.fetchval("SELECT count(*) FROM messages WHERE direction = 'inbound'") == 1


@requires_db
async def test_a_re_read_after_a_crash_does_not_duplicate(clean_db: None, workspace: dict) -> None:
    from core import db
    from worker.handlers.inbox_sync import sync_mailbox

    seeded = await seed(workspace)
    items = [
        imap.RawMessage(uid=5, raw=_raw(from_addr="dana@acme.com", in_reply_to="<orig@okom.ai>"))
    ]

    # Same UID read twice, as happens when the bookkeeping did not land the first time.
    await sync_mailbox(seeded["mailbox"], fetch=_fetcher(items))
    await sync_mailbox({**seeded["mailbox"], "imap_last_uid": 0}, fetch=_fetcher(items))

    assert await db.fetchval("SELECT count(*) FROM messages WHERE direction = 'inbound'") == 1
    assert await db.fetchval("SELECT count(*) FROM jobs WHERE kind = 'reply.process'") == 1


@requires_db
async def test_a_failed_read_is_shown_on_the_mailbox(clean_db: None, workspace: dict) -> None:
    from core.errors import ProviderError
    from core.repositories import sequences as sequences_repo
    from worker.handlers import inbox_sync

    seeded = await seed(workspace)

    async def broken(credentials: dict, *, after_uid: int, **_: Any) -> list[imap.RawMessage]:
        raise ProviderError(
            "imap", "The mail server rejected the mailbox password", retryable=False
        )

    monkey_fetch = broken
    original = inbox_sync.imap.fetch_new
    inbox_sync.imap.fetch_new = monkey_fetch  # type: ignore[assignment]
    try:
        from datetime import UTC, datetime

        from core.queue.queue import Job

        result = await inbox_sync.inbox_sync_tick(
            Job(
                id="j",
                workspace_id=None,
                kind=inbox_sync.TICK,
                payload={},
                status="running",
                attempts=1,
                max_attempts=1,
                run_at=datetime.now(UTC),
            )
        )
    finally:
        inbox_sync.imap.fetch_new = original  # type: ignore[assignment]

    assert result["failed"] == 1
    mailbox = await sequences_repo.get_mailbox(seeded["mailbox"]["id"])
    assert "rejected the mailbox password" in mailbox["imap_last_error"]
    assert mailbox["imap_synced_at"] is None


@requires_db
async def test_sync_tick_schedules_its_successor(clean_db: None) -> None:
    from core import db
    from worker.handlers import inbox_sync

    for _ in range(3):
        await inbox_sync.ensure_sync_scheduled()

    assert (
        await db.fetchval(
            "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')",
            inbox_sync.TICK,
        )
        == 1
    )
