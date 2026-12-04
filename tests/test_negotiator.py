"""The reply negotiator: classification, its consequences, drafting and the send path.

The pure parts (escalation detection, range rewriting, meeting slots, draft checks) run on
a bare checkout. The rest is integration against Postgres with the vendor HTTP call
stubbed the way tests/test_llm_providers.py does it, so the real OpenAI adapter, the real
meter and the real budget guard all run. What is proved is what matters: a label lands on
the row, an unsubscribe suppresses the address, a draft becomes an approval, and a reply
the workspace opted to auto-send still waits for the mailbox's daily cap.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from core.agents.email_writer import Brand
from core.agents.negotiator import (
    TIMES_OFFERED_FOR,
    MeetingSlot,
    NegotiationRequest,
    build_negotiator_message,
    build_negotiator_system,
    check_draft,
    detect_escalation,
    draft_reply,
    find_unbacked_terms,
    has_unsubscribe_intent,
    looks_like_bounce,
    normalise_ranges,
    propose_meeting_slots,
    reply_subject,
)
from core.providers.base import UsageContext
from core.providers.llm import LLMResponse, OpenAIProvider
from core.queue.queue import Job
from tests.conftest import requires_db

ACME = Brand(
    company_name="Acme Analytics",
    summary="Acme sells product analytics for B2B SaaS teams.",
    what_we_sell="Self-serve product analytics.",
    proof_points=["Used by 400 SaaS teams", "Plans start at $99 per month"],
)

LONDON = ZoneInfo("Europe/London")
FRIDAY = datetime(2026, 9, 4, 15, 30, tzinfo=LONDON)
WORKSPACE = {
    "timezone": "Europe/London",
    "send_window_start": 9,
    "send_window_end": 17,
    "send_on_weekends": False,
}


# ─── Escalation and heuristics (no DB) ───────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("I will be speaking to our lawyer about this.", "legal"),
        ("Please refund the charge from last month.", "refund"),
        ("This is unacceptable, stop harassing me.", "anger"),
        ("Sure, happy to talk next week.", ""),
        ("<p>Can you send pricing?</p>", ""),
    ],
)
def test_escalation_is_detected_in_code(text: str, reason: str) -> None:
    assert detect_escalation(text) == reason


def test_bounces_are_recognised_without_a_model() -> None:
    assert looks_like_bounce("MAILER-DAEMON@mx.example.com", "anything") is True
    assert looks_like_bounce("dana@acme.com", "Undeliverable: Quick question") is True
    assert looks_like_bounce("dana@acme.com", "Re: Quick question") is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Please unsubscribe me from this list.", True),
        ("Can you unsubscribe me?", True),
        ("Please remove me from your list.", True),
        ("Take me off this list please.", True),
        ("Stop emailing me, thanks.", True),
        ("Don't contact me again.", True),
        ("Opt me out please.", True),
        ("I'd like to opt-out.", True),
        # The bare word with no first-person directive is not an unsubscribe request --
        # this is the case a keyword match would have wrongly caught.
        ("I saw the unsubscribe link in your last email.", False),
        ("Does your unsubscribe process actually work?", False),
        ("You are receiving this because you opted in. Unsubscribe.", False),
        ("Sure, happy to chat next week.", False),
        # A negation governing the stop word asks to stay on the list, not leave it.
        ("Please don't unsubscribe me, I want to keep getting these.", False),
        ("I am not unsubscribing from this, just asking a question.", False),
        ("No need to opt me out, this is genuinely useful.", False),
        ("Please keep me on this list.", False),
        ("Keep me subscribed, thanks!", False),
        # The negation must not swallow a genuine request elsewhere in the same message.
        ("I'm not unsubscribing, but please stop emailing me spam.", True),
    ],
)
def test_unsubscribe_requires_a_directive_not_a_keyword(text: str, expected: bool) -> None:
    assert has_unsubscribe_intent(text) is expected


# ─── Hard rules (no DB) ──────────────────────────────────────────────────────


def test_ranges_are_written_as_x_to_y() -> None:
    assert normalise_ranges("a 20-30 minute call") == "a 20 to 30 minute call"
    assert normalise_ranges("2–3 weeks") == "2 to 3 weeks"
    assert normalise_ranges("already 20 to 30") == "already 20 to 30"
    # Dates and phone numbers are not ranges.
    assert normalise_ranges("on 2026-09-04") == "on 2026-09-04"
    assert normalise_ranges("call 555-123-4567") == "call 555-123-4567"


def test_prompt_carries_the_hard_rules() -> None:
    system = build_negotiator_system(ACME, sender_name="Sam")
    for rule in ("Never invent a fact", "Never promise a price", "em dashes", '"X to Y"'):
        assert rule in system, f"{rule!r} missing from the negotiator prompt"
    assert "Acme Analytics" in system
    assert "Skill: answering a reply" in system
    assert "Skill: sound like a person" in system
    assert system.endswith("Sender sign-off: Sam")
    assert "—" not in system


def test_not_now_is_asked_when_to_come_back_not_offered_times() -> None:
    """Three slots to someone who just said the timing is wrong reads as not listening."""
    assert "not_now" not in TIMES_OFFERED_FOR
    assert {"interested", "objection"} <= TIMES_OFFERED_FOR

    request = NegotiationRequest(
        label="not_now",
        reply={"id": "r1", "body_html": "<p>Maybe next quarter.</p>"},
        thread=[],
        meeting_slots=[],
    )
    message = build_negotiator_message(request)
    assert "MEETING TIMES" not in message
    assert "Offer no meeting times" in message
    assert (
        check_draft(
            "<p>Makes sense, thanks for saying so. Would early January be better?</p>",
            slots=[],
            brand=ACME,
        )
        == []
    )


def test_replies_are_held_to_the_same_humanizer_as_first_emails() -> None:
    problems = " ".join(
        check_draft(
            "<p>Great question! I hope this helps. Feel free to pick a time, {{first_name}}?</p>",
            slots=[],
            brand=ACME,
        )
    )
    assert '"great question"' in problems
    assert '"i hope this helps"' in problems
    assert '"feel free to"' in problems
    assert "{{first_name}}" in problems


def test_unbacked_pricing_is_caught_and_backed_pricing_is_not() -> None:
    assert find_unbacked_terms("<p>We can do $49 a month.</p>", ACME) == ["$49"]
    assert find_unbacked_terms("<p>Plans start at $99 per month.</p>", ACME) == []
    assert find_unbacked_terms("<p>There is a free trial.</p>", ACME) == ["free trial"]


def test_meeting_slots_land_inside_the_window_on_working_days() -> None:
    slots = propose_meeting_slots(WORKSPACE, now=FRIDAY)

    assert 2 <= len(slots) <= 3
    for slot in slots:
        assert slot.starts_at.tzinfo is not None
        assert 9 <= slot.starts_at.hour < 17
        assert slot.starts_at.weekday() < 5
        assert slot.starts_at > FRIDAY
        assert "Europe/London" in slot.label()
    assert len({slot.starts_at.date() for slot in slots}) == len(slots), "spread across days"
    assert len({slot.starts_at.hour for slot in slots}) > 1, "not all at the same hour"


def test_weekend_sending_allows_weekend_slots() -> None:
    slots = propose_meeting_slots({**WORKSPACE, "send_on_weekends": True}, now=FRIDAY)
    assert slots[0].starts_at.date() == datetime(2026, 9, 5, tzinfo=LONDON).date()


def test_draft_checks_name_every_violation() -> None:
    slots = [
        MeetingSlot(datetime(2026, 9, 7, 10, 0, tzinfo=LONDON), "Europe/London"),
        MeetingSlot(datetime(2026, 9, 8, 12, 0, tzinfo=LONDON), "Europe/London"),
    ]
    bad = "<p>We can leverage a $49 plan.</p><ul><li>x</li></ul>"
    problems = check_draft(bad, slots=slots, brand=ACME)
    joined = " ".join(problems)
    assert "MEETING TIMES" in joined
    assert "$49" in joined
    assert "leverage" in joined
    assert "No lists" in joined
    assert "meeting" in joined.lower()

    good = (
        "<p>Fair point on timing.</p>"
        "<p>Would Monday 7 September at 10:00 or Tuesday 8 September at 12:00 suit for a "
        "20 to 30 minute call?</p>"
    )
    assert check_draft(good, slots=slots, brand=ACME) == []


def test_reply_subject_threads_without_doubling_re() -> None:
    assert reply_subject("Quick question") == "Re: Quick question"
    assert reply_subject("RE: Quick question") == "RE: Quick question"
    assert reply_subject("") == "Re: Your reply"


# ─── The bounded drafting loop (no DB) ───────────────────────────────────────


class ScriptedLLM:
    """Returns canned structured outputs in order, counting calls."""

    def __init__(self, outputs: list[dict[str, Any]]) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    async def json_object(self, _ctx: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResponse]:
        self.prompts.append(kwargs["instruction"])
        return self.outputs.pop(0), LLMResponse(text="", input_tokens=1, output_tokens=1, credits=3)


def _request(slots: list[MeetingSlot]) -> NegotiationRequest:
    return NegotiationRequest(
        label="objection",
        reply={"id": "r1", "subject": "Re: Hello", "body_html": "<p>Too pricey for us.</p>"},
        thread=[
            {"id": "o1", "direction": "outbound", "subject": "Hello", "body_html": "<p>Hi</p>"}
        ],
        lead={"name": "Dana Reed", "company": "Acme"},
        campaign_brief="Book demos with heads of product.",
        sender_name="Sam",
        meeting_slots=slots,
    )


async def test_draft_is_sent_back_once_with_the_violation_named() -> None:
    slots = propose_meeting_slots(WORKSPACE, now=FRIDAY)
    times = [slot.starts_at.strftime("%H:%M") for slot in slots]
    good = (
        f"<p>Understood on price — it comes up.</p><p>Would {slots[0].label()} or "
        f"{slots[1].label()} work for a 20-30 minute look?</p>"
    )
    llm = ScriptedLLM(
        [
            {
                "body_html": "<p>We can do it for $49 a month, no question.</p>",
                "objection_answered": "price",
            },
            {"body_html": good, "objection_answered": "price"},
        ]
    )

    draft = await draft_reply(
        UsageContext(workspace_id="ws"),
        _request(slots),
        brand=ACME,
        llm=llm,  # type: ignore[arg-type]
    )

    assert draft.attempts == 2
    assert draft.needs_review == ""
    assert "$49" in llm.prompts[1], "the retry names the offending term"
    # Dashes and ranges are fixed in code, whatever the model produced.
    assert "—" not in draft.body_html
    assert "20 to 30" in draft.body_html
    assert draft.subject == "Re: Hello"
    assert draft.credits == 6
    assert all(time in draft.body_html for time in times[:2])


async def test_second_failure_is_flagged_for_a_person_not_sent() -> None:
    slots = propose_meeting_slots(WORKSPACE, now=FRIDAY)
    bad = {"body_html": "<p>Happy to offer a free trial.</p>", "objection_answered": "none"}
    llm = ScriptedLLM([bad, bad])

    draft = await draft_reply(
        UsageContext(workspace_id="ws"),
        _request(slots),
        brand=ACME,
        llm=llm,  # type: ignore[arg-type]
    )

    assert draft.attempts == 2
    assert "free trial" in draft.needs_review
    assert len(llm.prompts) == 2, "bounded: never a third attempt"


# ─── Integration ─────────────────────────────────────────────────────────────

pytestmark_db = requires_db


def _openai_payload(tool_args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "emit", "arguments": json.dumps(tool_args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 400, "completion_tokens": 120},
    }


def _good_draft() -> dict[str, Any]:
    slots = propose_meeting_slots(
        {"timezone": "UTC", "send_window_start": 9, "send_window_end": 17}
    )
    return {
        "body_html": (
            "<p>Thanks Dana, happy to walk you through it.</p>"
            f"<p>Would {slots[0].label()} or {slots[1].label()} work for a "
            "20 to 30 minute call?</p>"
        ),
        "objection_answered": "none",
    }


def stub_vendor(monkeypatch: pytest.MonkeyPatch, outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """The real OpenAI adapter with only the HTTP call replaced, so metering is real."""
    from worker.handlers import replies as handler

    state: dict[str, Any] = {"requests": []}
    queue = list(outputs)

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        state["requests"].append(kwargs.get("json_body") or {})
        return _openai_payload(queue.pop(0))

    monkeypatch.setattr(OpenAIProvider, "_request", fake_request)
    monkeypatch.setattr(handler, "llm_override", OpenAIProvider(api_key="test-key"))
    return state


async def seed_thread(workspace: dict, *, lead_email: str = "dana@acme.com") -> dict[str, Any]:
    """A campaign, a mailbox, one enrolled lead and the email we sent them."""
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    campaign = await campaigns_repo.create(
        workspace["id"], "Demo", "Book demos with heads of product."
    )
    mailbox = await sequences_repo.create_mailbox(
        workspace["id"],
        email="sam@okom.ai",
        display_name="Sam",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="sam@okom.ai",
        smtp_password="secret",
        daily_cap=3,
        start_warmup=False,
    )
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "hi"}, {"label": "B", "delay_days": 3}],
    )
    lead_id = (
        await leads_repo.upsert_many(
            workspace["id"],
            campaign["id"],
            [{"external_key": "acme.com", "email": lead_email, "name": "Dana Reed", "role": "VP"}],
        )
    )[0]
    enrollment_id = await sequences_repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_id
    )
    await sequences_repo.advance(enrollment_id, step_number=1, delay_days=3)
    await sequences_repo.record_message(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        enrollment_id=enrollment_id,
        lead_id=lead_id,
        mailbox_id=mailbox["id"],
        step_number=1,
        to_email=lead_email,
        from_email="sam@okom.ai",
        subject="Quick question",
        body_html="<p>Hi Dana, would a demo help?</p>",
        message_id="<orig@okom.ai>",
        thread_id="<orig@okom.ai>",
    )
    return {
        "campaign_id": campaign["id"],
        "mailbox_id": mailbox["id"],
        "lead_id": lead_id,
        "enrollment_id": enrollment_id,
    }


async def arrive(
    workspace: dict,
    body: str,
    *,
    from_email: str = "dana@acme.com",
    subject: str = "Re: Quick question",
) -> dict[str, Any]:
    from core.repositories import replies as replies_repo

    return await replies_repo.record_inbound(
        workspace_id=workspace["id"],
        from_email=from_email,
        to_email="sam@okom.ai",
        subject=subject,
        body_html=body,
        message_id="<reply-1@acme.com>",
        in_reply_to="<orig@okom.ai>",
    )


def job_for(workspace: dict, message_id: str) -> Job:
    return Job(
        id="job",
        workspace_id=workspace["id"],
        kind="reply.process",
        payload={"message_id": message_id},
        status="running",
        attempts=1,
        max_attempts=5,
        run_at=datetime.now(UTC),
    )


@requires_db
async def test_inbound_is_matched_to_its_thread_and_queued(clean_db: None, workspace: dict) -> None:
    from core import db

    seeded = await seed_thread(workspace)
    inbound = await arrive(workspace, "<p>Sure, tell me more.</p>")

    assert inbound["campaign_id"] == seeded["campaign_id"]
    assert inbound["lead_id"] == seeded["lead_id"]
    assert inbound["enrollment_id"] == seeded["enrollment_id"]
    assert inbound["thread_id"] == "<orig@okom.ai>"
    assert await db.fetchval(
        "SELECT replied_at IS NOT NULL FROM messages WHERE message_id = '<orig@okom.ai>'"
    )
    assert await db.fetchval("SELECT count(*) FROM jobs WHERE kind = 'reply.process'") == 1, (
        "classification is queued with the row, in the same transaction"
    )


@requires_db
async def test_classification_writes_the_label_and_is_metered(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(
        workspace, "<p>Thursday after lunch is bad, can we do the week after?</p>"
    )
    vendor = stub_vendor(
        monkeypatch,
        [{"label": "not_now", "reason": "asked for the week after"}, _good_draft()],
    )

    result = await process_reply(job_for(workspace, inbound["id"]))

    row = await db.fetchrow(
        "SELECT reply_label, reply_escalation, reply_labeled_at FROM messages WHERE id = $1",
        inbound["id"],
    )
    assert row["reply_label"] == "not_now"
    assert row["reply_escalation"] == ""
    assert row["reply_labeled_at"] is not None
    assert result["label"] == "not_now"

    # Every call went through the meter: two structured calls, each billing input and output.
    usage = await db.fetch(
        "SELECT provider, operation, credits FROM usage_events WHERE campaign_id = $1",
        seeded["campaign_id"],
    )
    assert len(usage) == 4
    assert {u["provider"] for u in usage} == {"openai"}
    assert sum(u["credits"] for u in usage) > 0
    campaign = await campaigns_repo.get(seeded["campaign_id"])
    # Into cost, not spend: the model calls are what answering cost us, and the customer is
    # charged for delivered results rather than for the calls that produced them.
    assert campaign["cost_credits"] == sum(u["credits"] for u in usage)
    assert campaign["spent_credits"] == 0
    assert len(vendor["requests"]) == 2

    # The classifier saw the thread, not just the newest message.
    first_prompt = json.dumps(vendor["requests"][0])
    assert "would a demo help" in first_prompt

    # Running the job again is a no-op: no third model call, no second draft.
    again = await process_reply(job_for(workspace, inbound["id"]))
    assert again["skipped"] == "already processed"
    assert len(vendor["requests"]) == 2


@requires_db
async def test_unsubscribe_suppresses_the_address_and_stops_the_enrolment(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import sequences as sequences_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(workspace, "<p>Please remove me from your list.</p>")
    vendor = stub_vendor(monkeypatch, [{"label": "unsubscribe", "reason": "remove me"}])

    await process_reply(job_for(workspace, inbound["id"]))

    assert await sequences_repo.is_suppressed(workspace["id"], "Dana@Acme.com") is True
    enrollment = await db.fetchrow(
        "SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"]
    )
    assert enrollment["status"] == "unsubscribed"
    assert await db.fetchval("SELECT stage FROM leads WHERE id = $1", seeded["lead_id"]) == "closed"
    assert await sequences_repo.claim_due_enrollments(limit=10) == []
    assert await db.fetchval("SELECT count(*) FROM approvals") == 0, "nothing is drafted"
    assert len(vendor["requests"]) == 1


@requires_db
async def test_unsubscribe_label_without_intent_is_not_trusted(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second, code-level gate on top of the model: even if it says "unsubscribe",
    the address is not suppressed and the enrolment is not ended unless the fresh text
    actually asks to stop. Ending a conversation on a false positive is the harm this
    whole fix exists to prevent.
    """
    from core import db
    from core.repositories import sequences as sequences_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(
        workspace, "<p>Quick one: is there an unsubscribe link if I ever want to?</p>"
    )
    stub_vendor(
        monkeypatch,
        [{"label": "unsubscribe", "reason": "asked about unsubscribe"}, _good_draft()],
    )

    result = await process_reply(job_for(workspace, inbound["id"]))

    assert result["label"] == "not_now"
    assert await sequences_repo.is_suppressed(workspace["id"], "dana@acme.com") is False
    enrollment = await db.fetchrow(
        "SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"]
    )
    # Any human reply ends the sequence step the same way -- "replied", not "unsubscribed".
    # The address stays reachable; only the (false) suppression is what this guard blocks.
    assert enrollment["status"] == "replied"
    assert (
        await db.fetchval("SELECT reply_label FROM messages WHERE id = $1", inbound["id"])
        == "not_now"
    )


@requires_db
async def test_bounce_suppresses_the_lead_not_the_mailer_daemon(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import sequences as sequences_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(
        workspace,
        "<p>550 mailbox unavailable</p>",
        from_email="MAILER-DAEMON@mx.acme.com",
        subject="Undeliverable: Quick question",
    )
    vendor = stub_vendor(monkeypatch, [])

    await process_reply(job_for(workspace, inbound["id"]))

    assert (
        await db.fetchval("SELECT reply_label FROM messages WHERE id = $1", inbound["id"])
        == "bounce"
    )
    assert await sequences_repo.is_suppressed(workspace["id"], "dana@acme.com") is True
    assert await sequences_repo.is_suppressed(workspace["id"], "mailer-daemon@mx.acme.com") is False
    assert (
        await db.fetchval("SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"])
        == "bounced"
    )
    assert vendor["requests"] == [], "a bounce costs no credits"


@requires_db
async def test_gmail_reply_with_quoted_unsubscribe_footer_classifies_as_interested(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bug this guards against: Gmail glues the quoted original -- footer included --
    back into the body of a reply, so the classifier used to read our own outreach email's
    "Unsubscribe" link as part of "the newest reply" and mislabeled it. Both the raw and
    the quote-stripped text are stored, and only the stripped text reaches the model.
    """
    from core import db
    from tests.test_mail_quoting import GMAIL_REPLY
    from worker.handlers.replies import process_reply

    await seed_thread(workspace)
    inbound = await arrive(workspace, GMAIL_REPLY)
    vendor = stub_vendor(
        monkeypatch, [{"label": "interested", "reason": "wants a call"}, _good_draft()]
    )

    result = await process_reply(job_for(workspace, inbound["id"]))

    assert result["label"] == "interested"
    row = await db.fetchrow(
        "SELECT reply_label, body_html, body_stripped FROM messages WHERE id = $1", inbound["id"]
    )
    assert row["reply_label"] == "interested"
    # Raw storage keeps the quoted original and its footer, for display and audit.
    assert "unsubscribe" in row["body_html"].lower()
    assert "gmail_quote" in row["body_html"].lower()
    # The stripped text the model actually saw has none of it.
    assert "unsubscribe" not in row["body_stripped"].lower()
    assert "wrote:" not in row["body_stripped"].lower()
    assert row["body_stripped"] == (
        "Sounds interesting, let's set up a call next week. What times work for you?"
    )

    # Only the user-role content is the actual reply text; the system prompt legitimately
    # names "unsubscribe" as one of the seven labels the model may choose from.
    user_content = next(
        m["content"] for m in vendor["requests"][0]["messages"] if m["role"] == "user"
    ).lower()
    assert "unsubscribe" not in user_content
    assert "opted in" not in user_content
    assert "okom.ai/u/xyz" not in user_content
    assert "what times work for you" in user_content


@requires_db
async def test_interested_reply_becomes_a_draft_approval(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import replies as replies_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(workspace, "<p>Sure, what does it cost?</p>")
    stub_vendor(monkeypatch, [{"label": "interested", "reason": "asked about cost"}, _good_draft()])

    result = await process_reply(job_for(workspace, inbound["id"]))

    approvals = await replies_repo.pending_drafts(workspace["id"])
    assert len(approvals) == 1
    approval = approvals[0]
    assert approval["id"] == result["approval_id"]
    assert approval["kind"] == "reply_draft"
    assert approval["campaign_id"] == seeded["campaign_id"]
    payload = approval["payload"]
    assert payload["message_id"] == inbound["id"]
    assert payload["label"] == "interested"
    assert payload["subject"] == "Re: Quick question"
    assert payload["to_email"] == "dana@acme.com"
    assert payload["in_reply_to"] == "<reply-1@acme.com>"
    assert payload["needs_review"] == ""
    assert len(payload["meeting_slots"]) >= 2
    assert "?" in payload["body_html"]

    # Nothing has been scheduled or sent: the draft waits for a person.
    assert (
        await db.fetchval(
            "SELECT count(*) FROM messages WHERE direction = 'outbound' AND status = 'pending'"
        )
        == 0
    )
    assert (
        await db.fetchval("SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"])
        == "replied"
    )
    assert (
        await db.fetchval("SELECT stage FROM leads WHERE id = $1", seeded["lead_id"]) == "replied"
    )

    # The campaign page's lead-selection list does not pick it up.
    assert (
        await db.fetchval(
            "SELECT count(*) FROM approvals WHERE campaign_id = $1 AND kind = 'lead_selection'",
            seeded["campaign_id"],
        )
        == 0
    )

    # The inbox row carries the label and the draft.
    from core.repositories import analytics

    listed = (await analytics.inbox(workspace["id"]))["messages"][0]
    assert listed["reply_label"] == "interested"
    assert listed["draft_id"] == approval["id"]
    assert listed["reply_status"] is None
    assert (await analytics.inbox(workspace["id"], needs_human=True))["total"] == 1


@requires_db
async def test_legal_mention_escalates_without_a_draft(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from worker.handlers.replies import process_reply

    await seed_thread(workspace)
    inbound = await arrive(
        workspace, "<p>Interesting, but our legal team will need to review any contract.</p>"
    )
    vendor = stub_vendor(monkeypatch, [{"label": "interested", "reason": "interesting"}])

    result = await process_reply(job_for(workspace, inbound["id"]))

    row = await db.fetchrow(
        "SELECT reply_label, reply_escalation FROM messages WHERE id = $1", inbound["id"]
    )
    assert row["reply_label"] == "interested"
    assert row["reply_escalation"] == "legal"
    assert result["escalated"] == "legal"
    assert await db.fetchval("SELECT count(*) FROM approvals") == 0
    assert len(vendor["requests"]) == 1, "classified, never drafted"


@requires_db
async def test_budget_cap_stops_the_negotiator_before_it_spends(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.billing import credits, pricing
    from core.repositories import campaigns as campaigns_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    # The cap is measured against what the customer was charged, and only a delivered result
    # charges them -- so reaching it means having delivered something, not having spent.
    price = pricing.result_price(pricing.CONTACT_FOUND)
    await campaigns_repo.update(seeded["campaign_id"], budget_credits=price)
    await credits.grant(workspace["id"], price, reason="test")
    await credits.charge_result(
        workspace["id"], pricing.CONTACT_FOUND, campaign_id=seeded["campaign_id"]
    )
    inbound = await arrive(workspace, "<p>Sure, tell me more.</p>")
    vendor = stub_vendor(monkeypatch, [{"label": "interested", "reason": "x"}, _good_draft()])

    result = await process_reply(job_for(workspace, inbound["id"]))

    assert result == {"escalated": "budget"}
    assert vendor["requests"] == []
    row = await db.fetchrow(
        "SELECT reply_label, reply_escalation FROM messages WHERE id = $1", inbound["id"]
    )
    assert row["reply_label"] is None
    assert row["reply_escalation"] == "budget"


@requires_db
async def test_auto_send_schedules_the_reply_and_the_daily_cap_still_applies(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.mail.smtp import SendResult
    from core.repositories import replies as replies_repo
    from core.repositories import sequences as sequences_repo
    from core.repositories import workspaces as workspaces_repo
    from worker.handlers import sending
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    await workspaces_repo.update_settings(workspace["id"], reply_auto_send_labels=["interested"])
    inbound = await arrive(workspace, "<p>Sure, tell me more.</p>")
    stub_vendor(monkeypatch, [{"label": "interested", "reason": "x"}, _good_draft()])

    result = await process_reply(job_for(workspace, inbound["id"]))

    assert "scheduled" in result
    assert await db.fetchval("SELECT count(*) FROM approvals") == 0, "opted in: no approval"
    pending = await db.fetchrow("SELECT * FROM messages WHERE id = $1", result["scheduled"])
    assert pending["status"] == "pending"
    assert pending["direction"] == "outbound"
    assert str(pending["reply_to_message_id"]) == inbound["id"]
    assert pending["scheduled_at"] is not None

    # Same tick, same guards: with the mailbox's cap spent, the reply waits for tomorrow.
    assert [await sequences_repo.claim_send_slot(seeded["mailbox_id"]) for _ in range(3)] == [
        True,
        True,
        True,
    ]
    sent: list[Any] = []

    async def fake_send(_credentials: Any, outgoing: Any) -> SendResult:
        sent.append(outgoing)
        return SendResult(message_id="<reply-out@okom.ai>", accepted=True)

    async def no_jitter() -> None:
        return None

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending, "_jitter", no_jitter)
    monkeypatch.setattr(sending.smtp, "send", fake_send)

    claimed = await replies_repo.claim_due_replies(limit=5)
    assert [row["id"] for row in claimed] == [str(pending["id"])]
    assert await sending._process_reply(claimed[0]) is False
    assert sent == []
    deferred = await db.fetchrow(
        "SELECT status, error, scheduled_at FROM messages WHERE id = $1", pending["id"]
    )
    assert deferred["status"] == "pending"
    assert deferred["error"] == "daily_cap_reached"
    assert deferred["scheduled_at"] > datetime.now(UTC)
    assert await replies_repo.claim_due_replies(limit=5) == [], "pushed forward, not re-claimed"

    # A new day: the same row goes out, threaded under the original.
    await db.execute(
        "UPDATE mailboxes SET sends_today_on = CURRENT_DATE - 1 WHERE id = $1", seeded["mailbox_id"]
    )
    await db.execute(
        "UPDATE messages SET scheduled_at = now() - interval '1 minute' WHERE id = $1",
        pending["id"],
    )
    claimed = await replies_repo.claim_due_replies(limit=5)
    assert await sending._process_reply(claimed[0]) is True

    assert len(sent) == 1
    assert sent[0].to_email == "dana@acme.com"
    assert sent[0].subject == "Re: Quick question"
    assert sent[0].in_reply_to == "<reply-1@acme.com>"
    assert sent[0].references == "<orig@okom.ai> <reply-1@acme.com>"
    assert sent[0].from_email == "sam@okom.ai"
    done = await db.fetchrow(
        "SELECT status, message_id, sent_at FROM messages WHERE id = $1", pending["id"]
    )
    assert done["status"] == "sent"
    assert done["message_id"] == "<reply-out@okom.ai>"
    assert done["sent_at"] is not None

    from core.repositories import analytics

    listed = (await analytics.inbox(workspace["id"]))["messages"][0]
    assert listed["reply_status"] == "sent"


@requires_db
async def test_suppressed_after_approval_is_never_sent(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import replies as replies_repo
    from core.repositories import sequences as sequences_repo
    from worker.handlers import sending

    seeded = await seed_thread(workspace)
    inbound = await arrive(workspace, "<p>Sure.</p>")
    reply_id = await replies_repo.schedule_reply(
        workspace_id=workspace["id"],
        campaign_id=seeded["campaign_id"],
        enrollment_id=seeded["enrollment_id"],
        lead_id=seeded["lead_id"],
        mailbox_id=seeded["mailbox_id"],
        reply_to_message_id=inbound["id"],
        to_email="dana@acme.com",
        subject="Re: Quick question",
        body_html="<p>Great</p>",
        in_reply_to="<reply-1@acme.com>",
        thread_id="<orig@okom.ai>",
    )
    await sequences_repo.suppress(workspace["id"], email="dana@acme.com", reason="unsubscribed")
    called = False

    async def fake_send(*_args: Any, **_kwargs: Any) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(sending, "_inside_send_window", lambda workspace: True)
    monkeypatch.setattr(sending.smtp, "send", fake_send)

    claimed = await replies_repo.claim_due_replies(limit=5)
    assert await sending._process_reply(claimed[0]) is False
    assert called is False
    assert await db.fetchval("SELECT status FROM messages WHERE id = $1", reply_id) == "failed"


@requires_db
async def test_migration_is_rerunnable(clean_db: None) -> None:
    from core import db

    path = (
        Path(__file__).parent.parent / "db" / "migrations" / "20260904000100_reply_negotiator.sql"
    )
    sql = path.read_text(encoding="utf-8")
    await db.execute(sql)
    await db.execute(sql)


# ─── The inbox API ───────────────────────────────────────────────────────────


@pytest.fixture
async def client(clean_db: None):  # noqa: ANN201
    os.environ["AUTH_DEV_MODE"] = "true"
    os.environ["ENV"] = "test"

    from core.config import get_settings

    get_settings.cache_clear()

    import httpx

    from api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    get_settings.cache_clear()


USER = {"X-Dev-User": "sam@acme.test"}


@requires_db
async def test_approving_a_draft_schedules_the_edited_reply(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from worker.handlers.replies import process_reply

    workspace = (await client.post("/workspaces", json={"name": "Acme"}, headers=USER)).json()
    ws = {"id": workspace["id"]}
    await seed_thread(ws)
    inbound = await arrive(ws, "<p>Sure, what does it cost?</p>")
    stub_vendor(monkeypatch, [{"label": "interested", "reason": "x"}, _good_draft()])
    await process_reply(job_for(ws, inbound["id"]))

    listed = (await client.get(f"/workspaces/{ws['id']}/inbox", headers=USER)).json()
    message = listed["messages"][0]
    assert message["reply_label"] == "interested"
    assert message["draft_id"]

    drafts = (await client.get(f"/workspaces/{ws['id']}/inbox/drafts", headers=USER)).json()
    assert [d["id"] for d in drafts] == [message["draft_id"]]

    response = await client.post(
        f"/workspaces/{ws['id']}/inbox/drafts/{message['draft_id']}",
        json={"approve": True, "body_html": "<p>Edited — see you Tuesday 10:00?</p>"},
        headers=USER,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "scheduled"

    scheduled = await db.fetchrow("SELECT * FROM messages WHERE id = $1", body["message_id"])
    assert scheduled["status"] == "pending"
    assert "—" not in scheduled["body_html"]
    assert "Edited, see you Tuesday 10:00?" in scheduled["body_html"]
    assert scheduled["subject"] == "Re: Quick question"

    approval = await db.fetchrow(
        "SELECT status, selection FROM approvals WHERE id = $1", message["draft_id"]
    )
    assert approval["status"] == "approved"
    assert approval["selection"] == [body["message_id"]]

    again = await client.post(
        f"/workspaces/{ws['id']}/inbox/drafts/{message['draft_id']}",
        json={"approve": True},
        headers=USER,
    )
    assert again.status_code == 409

    thread = (
        await client.get(f"/workspaces/{ws['id']}/inbox/{inbound['id']}/thread", headers=USER)
    ).json()
    assert [item["direction"] for item in thread] == ["outbound", "inbound", "outbound"]


@requires_db
async def test_auto_send_setting_only_accepts_negotiable_labels(client: Any) -> None:
    workspace = (await client.post("/workspaces", json={"name": "Acme"}, headers=USER)).json()
    assert workspace["reply_auto_send_labels"] == []

    ok = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"reply_auto_send_labels": ["not_now", "interested"]},
        headers=USER,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["reply_auto_send_labels"] == ["interested", "not_now"]

    bad = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"reply_auto_send_labels": ["unsubscribe"]},
        headers=USER,
    )
    assert bad.status_code == 422


@requires_db
async def test_a_hard_bounce_marks_the_address_dead_for_every_workspace(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notice's 5.1.1 is the answer a probe would have given, arriving late: it goes
    on the lead and into the shared outcome record, and the enrolment ends."""
    from core import db
    from core.repositories import domains as domains_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(
        workspace,
        "<p>Your message was not delivered to dana@acme.com because the address could not "
        "be found.</p><p>550 5.1.1 The email account that you tried to reach does not "
        "exist.</p>",
        from_email="mailer-daemon@googlemail.com",
        subject="Delivery Status Notification (Failure)",
    )
    stub_vendor(monkeypatch, [])

    await process_reply(job_for(workspace, inbound["id"]))

    assert (await domains_repo.outcome_for("dana@acme.com"))["outcome"] == "bounced"
    lead = await db.fetchrow("SELECT data FROM leads WHERE id = $1", seeded["lead_id"])
    assert lead["data"]["email_status"] == "invalid"
    assert lead["data"]["email_verification_reason"] == "mailbox_does_not_exist"
    assert (
        await db.fetchval("SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"])
        == "bounced"
    )


@requires_db
async def test_a_full_mailbox_bounce_ends_the_enrolment_but_keeps_the_address(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.repositories import domains as domains_repo
    from worker.handlers.replies import process_reply

    seeded = await seed_thread(workspace)
    inbound = await arrive(
        workspace,
        "<p>Final-Recipient: rfc822; dana@acme.com<br>Status: 5.2.2<br>"
        "Diagnostic-Code: smtp; 552 5.2.2 Mailbox full</p>",
        from_email="postmaster@acme.com",
        subject="Undeliverable: Quick question",
    )
    stub_vendor(monkeypatch, [])

    await process_reply(job_for(workspace, inbound["id"]))

    assert await domains_repo.outcome_for("dana@acme.com") is None
    lead = await db.fetchrow("SELECT data FROM leads WHERE id = $1", seeded["lead_id"])
    assert lead["data"]["email_status"] == "risky"
    assert (
        await db.fetchval("SELECT status FROM enrollments WHERE id = $1", seeded["enrollment_id"])
        == "bounced"
    )
