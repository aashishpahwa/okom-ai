"""Sending guards.

Every test here protects something outside the system: a person who unsubscribed, a
recipient's 3am, or the customer's sending domain reputation. SMTP itself is faked; the
guards that decide whether SMTP is reached at all are real.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.mail import smtp
from tests.conftest import requires_db

pytestmark = [requires_db]


# ─── MIME assembly ───────────────────────────────────────────────────────────


def test_message_is_text_only() -> None:
    """One text/plain part. Personal mail has no HTML alternative and no tracking."""
    message = smtp.build_message(
        smtp.OutgoingEmail(
            to_email="dana@acme.com",
            subject="Hello",
            body_html="<p>Hi Dana,</p><p>Nice post.</p>",
            from_email="sam@okom.ai",
            from_name="Sam",
        )
    )
    types = {part.get_content_type() for part in message.walk()}
    assert types == {"text/plain"}
    assert not message.is_multipart()
    assert message.get_content() == "Hi Dana,\n\nNice post.\n"
    assert message["From"] == "Sam <sam@okom.ai>"
    assert message["Message-ID"]


def test_follow_ups_carry_threading_headers() -> None:
    """Without these a follow-up lands as unrelated mail instead of under the original."""
    message = smtp.build_message(
        smtp.OutgoingEmail(
            to_email="dana@acme.com",
            subject="Re: Hello",
            body_html="<p>Following up</p>",
            from_email="sam@okom.ai",
            in_reply_to="<original@okom.ai>",
        )
    )
    assert message["In-Reply-To"] == "<original@okom.ai>"
    assert message["References"] == "<original@okom.ai>"


def test_no_unsubscribe_link_or_header_is_ever_added() -> None:
    """A one-to-one email carries no list machinery. Opting out is a reply, which the
    negotiator reads and suppresses."""
    message = smtp.build_message(
        smtp.OutgoingEmail(
            to_email="dana@acme.com",
            subject="Hello",
            body_html="<p>Hi</p>",
            from_email="sam@okom.ai",
        )
    )
    assert message["List-Unsubscribe"] is None
    assert message["List-Unsubscribe-Post"] is None
    assert "unsubscribe" not in message.as_string().lower()


def test_html_to_plain_strips_markup() -> None:
    plain = smtp.html_to_plain("<p>Hi Dana,</p><p>Nice <b>post</b>.</p>")
    assert "<p>" not in plain
    assert "Hi Dana," in plain
    assert "Nice post." in plain


# ─── Suppression ─────────────────────────────────────────────────────────────


async def test_suppressed_address_is_matched(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    await repo.suppress(workspace["id"], email="Dana@Acme.com", reason="unsubscribed")

    assert await repo.is_suppressed(workspace["id"], "dana@acme.com") is True
    assert await repo.is_suppressed(workspace["id"], "DANA@ACME.COM") is True
    assert await repo.is_suppressed(workspace["id"], "other@acme.com") is False


async def test_suppressing_a_domain_blocks_everyone_there(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    await repo.suppress(workspace["id"], domain="acme.com", reason="complained")

    assert await repo.is_suppressed(workspace["id"], "anyone@acme.com") is True
    assert await repo.is_suppressed(workspace["id"], "sam@other.com") is False


async def test_suppression_does_not_leak_between_workspaces(
    clean_db: None, workspace: dict
) -> None:
    """One customer's opt-out list must not silently block another customer's outreach."""
    from core import db
    from core.repositories import sequences as repo
    from core.repositories import workspaces as workspaces_repo

    other_user = await db.fetchval(
        "SELECT sync_auth_user($1, $2)", "auth_other", "other@example.test"
    )
    other = await workspaces_repo.create("Other Co", str(other_user))

    await repo.suppress(workspace["id"], email="dana@acme.com", reason="unsubscribed")

    assert await repo.is_suppressed(workspace["id"], "dana@acme.com") is True
    assert await repo.is_suppressed(other["id"], "dana@acme.com") is False


# ─── Mailbox caps and warmup ─────────────────────────────────────────────────


async def make_mailbox(
    workspace: dict, *, cap: int = 3, warmup: bool = False, increment: int = 5
) -> str:
    from core.repositories import sequences as repo

    mailbox = await repo.create_mailbox(
        workspace["id"],
        email="sam@okom.ai",
        display_name="Sam",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="sam@okom.ai",
        smtp_password="secret",
        daily_cap=cap,
        start_warmup=warmup,
        warmup_daily_increment=increment,
    )
    return mailbox["id"]


async def roll_to_a_new_day(mailbox_id: str) -> None:
    """Move the mailbox's counters back a day, so the next claim is a new day's first."""
    from core import db

    await db.execute(
        "UPDATE mailboxes SET sends_today_on = CURRENT_DATE - 1 WHERE id = $1", mailbox_id
    )


async def remaining_today(mailbox_id: str) -> int:
    from core import db

    return int(await db.fetchval("SELECT mailbox_remaining_today($1)", mailbox_id))


async def test_daily_cap_is_enforced(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=3)

    assert [await repo.claim_send_slot(mailbox_id) for _ in range(3)] == [True, True, True]
    assert await repo.claim_send_slot(mailbox_id) is False, "the fourth send exceeds the cap"


async def test_concurrent_claims_cannot_exceed_the_cap(clean_db: None, workspace: dict) -> None:
    """The same race as credits: check-then-increment in Python would lose it."""
    import asyncio

    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=5)
    outcomes = await asyncio.gather(*(repo.claim_send_slot(mailbox_id) for _ in range(20)))

    assert sum(outcomes) == 5


async def test_warmup_limits_a_new_mailbox_below_its_cap(clean_db: None, workspace: dict) -> None:
    """A brand-new domain that sends its full cap on day one gets filtered."""
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=100, warmup=True)

    assert await remaining_today(mailbox_id) == 5, "day one allows only the warmup increment"
    assert [await repo.claim_send_slot(mailbox_id) for _ in range(5)] == [True] * 5
    assert await repo.claim_send_slot(mailbox_id) is False, "day one is spent"

    # The allowance held steady across the day rather than doubling on the first send.
    await roll_to_a_new_day(mailbox_id)
    assert await remaining_today(mailbox_id) == 10, "the second sending day allows two steps"


async def test_warmup_counts_sending_days_not_calendar_days(
    clean_db: None, workspace: dict
) -> None:
    """A mailbox left idle must not arrive at its full cap having sent nothing.

    Reputation is built by a rising volume of delivered mail. The original ramp read the
    calendar, so a mailbox connected and then forgotten for a fortnight opened at full
    volume on the day someone finally used it, which is the failure warm-up exists to stop.
    """
    from core import db
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=100, warmup=True)
    assert await repo.claim_send_slot(mailbox_id) is True

    # A fortnight passes with nothing sent.
    await db.execute(
        """
        UPDATE mailboxes
           SET sends_today_on = CURRENT_DATE - 14,
               warmup_started_at = warmup_started_at - interval '14 days'
         WHERE id = $1
        """,
        mailbox_id,
    )

    assert await remaining_today(mailbox_id) == 10, "still the second sending day, not the 15th"


async def test_a_released_slot_gives_back_the_warmup_day(clean_db: None, workspace: dict) -> None:
    """A day whose only send failed before SMTP was reached did not build any reputation."""
    from core import db
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=100, warmup=True)
    assert await repo.claim_send_slot(mailbox_id) is True
    assert await repo.release_send_slot(mailbox_id) is True

    days = await db.fetchval("SELECT warmup_days_sent FROM mailboxes WHERE id = $1", mailbox_id)
    assert days == 0
    await roll_to_a_new_day(mailbox_id)
    assert await remaining_today(mailbox_id) == 5, "tomorrow is still the first sending day"


async def test_the_warmup_step_is_configurable(clean_db: None, workspace: dict) -> None:
    """An address with some sending history does not need to start at five a day."""
    mailbox_id = await make_mailbox(workspace, cap=60, warmup=True, increment=20)

    assert await remaining_today(mailbox_id) == 20


async def test_a_mailbox_connected_without_warmup_starts_at_its_cap(
    clean_db: None, workspace: dict
) -> None:
    mailbox_id = await make_mailbox(workspace, cap=40, warmup=False)

    assert await remaining_today(mailbox_id) == 40


# ─── Editing a connected mailbox ─────────────────────────────────────────────


async def test_pausing_a_mailbox_stops_it_and_resuming_clears_the_error(
    clean_db: None, workspace: dict
) -> None:
    """Pausing has to be reachable without disconnecting, which loses the warm-up history."""
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=10)
    await repo.set_mailbox_status(mailbox_id, "error", "Bad password")

    await repo.update_mailbox(mailbox_id, status="paused")
    assert await repo.claim_send_slot(mailbox_id) is False

    resumed = await repo.update_mailbox(mailbox_id, status="active")
    assert resumed["last_error"] == "", "a stale error under a working mailbox reads as broken"
    assert await repo.claim_send_slot(mailbox_id) is True


async def test_warmup_can_be_turned_off_and_started_again(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=100, warmup=True)
    assert await repo.claim_send_slot(mailbox_id) is True
    assert await remaining_today(mailbox_id) == 4

    off = await repo.update_mailbox(mailbox_id, warmup=False)
    assert off["warmup_started_at"] is None
    assert await remaining_today(mailbox_id) == 99, "the full cap, less what today already sent"

    # Starting a fresh ramp resets the counter: this mailbox is asking to build again.
    on = await repo.update_mailbox(mailbox_id, warmup=True)
    assert on["warmup_days_sent"] == 0
    await roll_to_a_new_day(mailbox_id)
    assert await remaining_today(mailbox_id) == 5


async def test_saving_the_form_twice_does_not_restart_a_running_ramp(
    clean_db: None, workspace: dict
) -> None:
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=100, warmup=True)
    assert await repo.claim_send_slot(mailbox_id) is True

    again = await repo.update_mailbox(mailbox_id, warmup=True, daily_cap=80)
    assert again["warmup_days_sent"] == 1, "day one already counted; saving is not a restart"
    assert again["daily_cap"] == 80


async def test_paused_mailbox_sends_nothing(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=10)
    await repo.set_mailbox_status(mailbox_id, "paused")

    assert await repo.claim_send_slot(mailbox_id) is False


async def test_counter_resets_on_a_new_day(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.repositories import sequences as repo

    mailbox_id = await make_mailbox(workspace, cap=2)
    await repo.claim_send_slot(mailbox_id)
    await repo.claim_send_slot(mailbox_id)
    assert await repo.claim_send_slot(mailbox_id) is False

    await db.execute(
        "UPDATE mailboxes SET sends_today_on = CURRENT_DATE - 1 WHERE id = $1", mailbox_id
    )
    assert await repo.claim_send_slot(mailbox_id) is True


async def test_smtp_password_is_encrypted_at_rest(clean_db: None, workspace: dict) -> None:
    """The old back-office wrote plaintext into a column named _encrypted."""
    from core import db

    mailbox_id = await make_mailbox(workspace)

    stored = await db.fetchval(
        "SELECT smtp_password_encrypted FROM mailboxes WHERE id = $1", mailbox_id
    )
    assert stored != "secret"
    assert "secret" not in stored

    from core.repositories import sequences as repo

    assert (await repo.smtp_credentials(mailbox_id))["password"] == "secret"


async def test_mailbox_listing_never_exposes_the_password(clean_db: None, workspace: dict) -> None:
    from core.repositories import sequences as repo

    await make_mailbox(workspace)
    listed = await repo.list_mailboxes(workspace["id"])

    assert listed
    for mailbox in listed:
        assert "smtp_password_encrypted" not in mailbox
        assert "oauth_refresh_token_encrypted" not in mailbox


# ─── Sending window ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("hour", "weekday_offset", "weekends", "expected"),
    [
        (10, 0, False, True),  # Monday mid-morning
        (3, 0, False, False),  # 3am
        (18, 0, False, False),  # after hours
        (10, 5, False, False),  # Saturday, weekends off
        (10, 5, True, True),  # Saturday, weekends allowed
    ],
)
def test_send_window(hour: int, weekday_offset: int, weekends: bool, expected: bool) -> None:
    from unittest.mock import patch

    from worker.handlers import sending

    # A Monday, so the offset lands on a predictable weekday.
    base = datetime(2026, 8, 17, hour, 0, tzinfo=UTC) + timedelta(days=weekday_offset)
    workspace = {
        "timezone": "UTC",
        "send_window_start": 9,
        "send_window_end": 17,
        "send_on_weekends": weekends,
    }

    with patch.object(sending, "_workspace_now", return_value=base):
        assert sending._inside_send_window(workspace) is expected


def test_unknown_timezone_falls_back_to_utc() -> None:
    """A bad timezone string must not crash the scheduler for every workspace."""
    from worker.handlers import sending

    now = sending._workspace_now({"timezone": "Mars/Olympus_Mons"})
    assert now.tzinfo is not None


# ─── Enrolment lifecycle ─────────────────────────────────────────────────────


async def test_claiming_due_enrollments_pushes_them_forward(
    clean_db: None, workspace: dict
) -> None:
    """A slow send must not let the next scheduler pass claim the same enrolment."""
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a.com", "email": "a@a.com"}]
    )
    await repo.enrol(workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_ids[0])

    first = await repo.claim_due_enrollments()
    assert len(first) == 1

    second = await repo.claim_due_enrollments()
    assert second == [], "an enrolment in flight must not be claimed twice"


async def test_enrolment_is_idempotent(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a.com", "email": "a@a.com"}]
    )

    first = await repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_ids[0]
    )
    again = await repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_ids[0]
    )

    assert first == again
    assert await db.fetchval("SELECT count(*) FROM enrollments") == 1


async def test_advance_schedules_the_next_step_in_the_future(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a.com", "email": "a@a.com"}]
    )
    enrollment_id = await repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_ids[0]
    )

    await repo.reschedule(enrollment_id, minutes=10, reason="daily_cap_reached")
    await repo.advance(enrollment_id, step_number=1, delay_days=3)

    row = await db.fetchrow(
        "SELECT current_step, next_run_at, stopped_reason FROM enrollments WHERE id = $1",
        enrollment_id,
    )
    assert row["current_step"] == 1
    assert row["next_run_at"] > datetime.now(UTC) + timedelta(days=2)
    assert row["stopped_reason"] == ""


# ─── The scheduler loop ──────────────────────────────────────────────────────


async def make_due_send(workspace: dict) -> tuple[str, dict]:
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    mailbox_id = await make_mailbox(workspace, cap=3)
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a", "email": "a@example.com"}]
    )
    await repo.enrol(workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_ids[0])
    claimed = await repo.claim_due_enrollments(limit=1)
    return mailbox_id, claimed[0]


async def test_missing_mailbox_persists_wait_reason(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo
    from worker.handlers import sending

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_id = (
        await leads_repo.upsert_many(
            workspace["id"], campaign["id"], [{"external_key": "a", "email": "a@example.test"}]
        )
    )[0]
    await repo.enrol(workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_id)
    enrollment = (await repo.claim_due_enrollments(limit=1))[0]

    assert await sending._process(enrollment) is False
    assert (
        await db.fetchval("SELECT stopped_reason FROM enrollments WHERE id = $1", enrollment["id"])
        == "mailbox_unavailable"
    )


async def test_send_window_persists_wait_reason(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from worker.handlers import sending

    _mailbox_id, enrollment = await make_due_send(workspace)
    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: False)

    assert await sending._process(enrollment) is False
    assert (
        await db.fetchval("SELECT stopped_reason FROM enrollments WHERE id = $1", enrollment["id"])
        == "outside_send_window"
    )


async def test_daily_cap_persists_wait_reason(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import sequences as repo
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)
    assert [await repo.claim_send_slot(mailbox_id) for _ in range(3)] == [True, True, True]
    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)

    assert await sending._process(enrollment) is False
    assert (
        await db.fetchval("SELECT stopped_reason FROM enrollments WHERE id = $1", enrollment["id"])
        == "daily_cap_reached"
    )


async def test_draft_failure_releases_slot_before_smtp(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.errors import ProviderError
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)
    smtp_called = False

    async def fail_draft(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise ProviderError("llm", "quota exceeded", retryable=True)

    async def fake_send(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        nonlocal smtp_called
        smtp_called = True

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "draft_email", fail_draft)
    monkeypatch.setattr(sending.smtp, "send", fake_send)

    with pytest.raises(ProviderError, match="quota exceeded"):
        await sending._process(enrollment)

    assert smtp_called is False
    assert await db.fetchval("SELECT sends_today FROM mailboxes WHERE id = $1", mailbox_id) == 0


async def test_smtp_failure_keeps_reserved_slot(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.agents.email_writer import Draft
    from core.errors import ProviderError
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)

    async def fake_draft(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return Draft(subject="Hello", body_html="<p>Hello</p>", words=1, credits=0)

    async def no_jitter() -> None:
        return None

    async def fail_smtp(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise ProviderError("smtp", "connection dropped", retryable=True)

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "draft_email", fake_draft)
    monkeypatch.setattr(sending, "_jitter", no_jitter)
    monkeypatch.setattr(sending.smtp, "send", fail_smtp)

    with pytest.raises(ProviderError, match="connection dropped"):
        await sending._process(enrollment)

    assert await db.fetchval("SELECT sends_today FROM mailboxes WHERE id = $1", mailbox_id) == 1
    assert await db.fetchval("SELECT status FROM messages") == "failed"


async def test_restarted_first_step_opens_a_fresh_thread(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second demo run must not reply to or prompt from the previous run's thread."""
    from core import db
    from core.agents.email_writer import Draft
    from core.mail.smtp import SendResult
    from core.repositories import sequences as repo
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)
    campaign_id = str(
        await db.fetchval(
            "SELECT campaign_id FROM sequences WHERE id = $1", enrollment["sequence_id"]
        )
    )
    await repo.record_message(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        enrollment_id=enrollment["id"],
        lead_id=enrollment["lead_id"],
        mailbox_id=mailbox_id,
        step_number=1,
        to_email="a@example.com",
        from_email="sam@okom.ai",
        subject="Previous run",
        body_html="<p>Old</p>",
        message_id="<previous@example.test>",
    )
    captured: dict = {}

    async def fake_draft(_context, request, **_kwargs):  # noqa: ANN001, ANN202
        captured["previous_steps"] = request.previous_steps
        return Draft(subject="Fresh subject", body_html="<p>Hello</p>", words=1, credits=0)

    async def fake_send(_credentials, outgoing):  # noqa: ANN001, ANN202
        captured["in_reply_to"] = outgoing.in_reply_to
        captured["subject"] = outgoing.subject
        return SendResult(message_id="<fresh@example.test>", accepted=True)

    async def no_jitter() -> None:
        return None

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "draft_email", fake_draft)
    monkeypatch.setattr(sending, "_jitter", no_jitter)
    monkeypatch.setattr(sending.smtp, "send", fake_send)

    assert await sending._process(enrollment) is True
    assert captured == {
        "previous_steps": [],
        "in_reply_to": "",
        "subject": "Fresh subject",
    }


async def test_tick_schedules_its_successor(clean_db: None, workspace: dict) -> None:
    """Regression: a constant dedupe key collided with the running tick.

    The tick still holds its key until the handler returns, so enqueueing the next one
    under the same key was swallowed and the loop stopped after exactly one tick. Nothing
    failed loudly; email simply never went out again.
    """
    from core import db
    from core.queue import queue
    from worker.handlers import sending

    # Seed through the same helper as production, already due. Unlike moving only run_at,
    # this keeps the scheduled instant and its minute-bucket key in sync.
    await sending._schedule_next_tick(-1)  # noqa: SLF001 - this is the scheduler regression
    claimed = await queue.claim("worker-a", limit=5)
    assert len(claimed) == 1

    # Runs while the claimed tick is still 'running', exactly as in production.
    await sending.sending_tick(claimed[0])

    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status = 'pending'", sending.TICK
    )
    assert pending == 1, "each tick must queue its successor"


async def test_ensure_tick_is_idempotent(clean_db: None, workspace: dict) -> None:
    """Several workers booting at once must not start several send loops."""
    from core import db
    from worker.handlers import sending

    for _ in range(4):
        await sending.ensure_tick_scheduled()

    count = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')",
        sending.TICK,
    )
    assert count == 1


async def test_ensure_tick_revives_a_lost_loop(clean_db: None, workspace: dict) -> None:
    """If a tick dies, the reaper's upkeep hook restarts the loop."""
    from core import db
    from core.queue import queue
    from worker.handlers import sending

    await sending.ensure_tick_scheduled()
    await db.execute("UPDATE jobs SET run_at = now() - interval '1 second'")
    claimed = await queue.claim("worker-a", limit=1)
    await queue.fail(claimed[0].id, "worker exploded", retryable=False)

    assert (
        await db.fetchval(
            "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending','running')",
            sending.TICK,
        )
        == 0
    )

    await sending.ensure_tick_scheduled()

    assert (
        await db.fetchval(
            "SELECT count(*) FROM jobs WHERE kind = $1 AND status = 'pending'", sending.TICK
        )
        == 1
    )


async def test_enrolments_are_held_until_someone_releases_them(
    clean_db: None, workspace: dict
) -> None:
    """A drafted campaign must not start emailing strangers on its own.

    The send loop only claims enrolments that are 'active', so enrolling as 'paused' lets
    the whole pipeline run -- find, research, enrol -- with nothing leaving the building.
    """
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign["id"],
        [{"external_key": "a", "email": "editor@blog.test", "domain": "blog.test"}],
        source_node_id="src",
    )

    await repo.enrol(
        workspace_id=workspace["id"],
        sequence_id=sequence_id,
        lead_id=lead_ids[0],
        status="paused",
    )

    assert await repo.claim_due_enrollments(limit=10) == [], "held enrolments must not send"
    assert await repo.paused_count(campaign["id"]) == 1

    released = await repo.release_paused(campaign["id"])
    assert released == 1, "release must count every enrolment it armed, not just the first"

    claimed = await repo.claim_due_enrollments(limit=10)
    assert len(claimed) == 1


async def test_reactivating_enrollment_clears_stale_stop_reason(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a", "email": "a@example.com"}]
    )
    enrollment_id = await repo.enrol(
        workspace_id=workspace["id"],
        sequence_id=sequence_id,
        lead_id=lead_ids[0],
        status="paused",
    )
    await repo.finish(enrollment_id, "paused", "Old failure")

    assert await repo.release_paused(campaign["id"]) == 1

    row = await db.fetchrow(
        "SELECT status, stopped_reason FROM enrollments WHERE id = $1", enrollment_id
    )
    assert row["status"] == "active"
    assert row["stopped_reason"] == ""


async def test_a_refused_recipient_ends_the_enrolment_and_leaves_the_mailbox_alone(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 550 for the recipient is a fact about the address, not the customer's inbox:
    the lead is marked, the address is remembered as bounced for every workspace, the
    enrolment ends, and the mailbox stays active."""
    from core import db
    from core.agents.email_writer import Draft
    from core.errors import RecipientRefused
    from core.repositories import domains as domains_repo
    from core.repositories import sequences as repo
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)

    async def fake_draft(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return Draft(subject="Hello", body_html="<p>Hello</p>", words=1, credits=0)

    async def no_jitter() -> None:
        return None

    async def refuse(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RecipientRefused({"a@example.com": (550, "5.1.1 User unknown")})

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "draft_email", fake_draft)
    monkeypatch.setattr(sending, "_jitter", no_jitter)
    monkeypatch.setattr(sending.smtp, "send", refuse)

    assert await sending._process(enrollment) is False

    assert await db.fetchval("SELECT status FROM mailboxes WHERE id = $1", mailbox_id) == "active"
    assert await db.fetchval("SELECT status FROM messages") == "bounced"
    assert (
        await db.fetchval("SELECT status FROM enrollments WHERE id = $1", enrollment["id"])
        == "bounced"
    )
    assert await repo.is_suppressed(workspace["id"], "a@example.com") is True
    assert (await domains_repo.outcome_for("a@example.com"))["outcome"] == "bounced"
    lead = await db.fetchrow("SELECT data FROM leads WHERE email = 'a@example.com'")
    assert lead["data"]["email_status"] == "invalid"
    assert lead["data"]["email_verification_reason"] == "mailbox_does_not_exist"


async def test_a_policy_refusal_ends_the_enrolment_without_condemning_the_address(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.agents.email_writer import Draft
    from core.errors import RecipientRefused
    from core.repositories import domains as domains_repo
    from core.repositories import sequences as repo
    from worker.handlers import sending

    mailbox_id, enrollment = await make_due_send(workspace)

    async def fake_draft(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return Draft(subject="Hello", body_html="<p>Hello</p>", words=1, credits=0)

    async def no_jitter() -> None:
        return None

    async def refuse(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RecipientRefused({"a@example.com": (554, "5.7.1 Relay access denied")})

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "draft_email", fake_draft)
    monkeypatch.setattr(sending, "_jitter", no_jitter)
    monkeypatch.setattr(sending.smtp, "send", refuse)

    assert await sending._process(enrollment) is False
    assert await db.fetchval("SELECT status FROM mailboxes WHERE id = $1", mailbox_id) == "active"
    assert await repo.is_suppressed(workspace["id"], "a@example.com") is False
    assert await domains_repo.outcome_for("a@example.com") is None
    lead = await db.fetchrow("SELECT data FROM leads WHERE email = 'a@example.com'")
    assert lead["data"]["email_status"] == "risky"
