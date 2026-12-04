"""The send review: a finished run holds everyone it found until a person answers for each.

What is protected here is outside the system: a stranger who must not be emailed because
nobody approved them, and one the customer declined who must not be emailed later by a
re-run, a stale screen, or a request naming them anyway.
"""

from __future__ import annotations

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


async def held_campaign(
    workspace: dict, *, people: int = 3, prefix: str = "p"
) -> tuple[dict, str, list[str]]:
    """A finished run: a campaign, its two-step sequence, and `people` leads held for a yes."""
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as repo

    campaign = await campaigns_repo.create(workspace["id"], f"C {prefix}", "g")
    sequence_id = await repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign["id"],
        node_id="send",
        steps=[
            {"label": "Intro", "delay_days": 0, "prompt": "hi"},
            {"label": "Nudge", "delay_days": 3, "prompt": "again"},
        ],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign["id"],
        [
            {
                "external_key": f"{prefix}{i}",
                "email": f"{prefix}{i}@acme.test",
                "contact_name": f"Person {prefix}{i}",
            }
            for i in range(people)
        ],
    )
    for lead_id in lead_ids:
        await repo.enrol(
            workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=lead_id, status="paused"
        )
    return campaign, sequence_id, lead_ids


async def make_mailbox(workspace: dict) -> None:
    from core.repositories import sequences as repo

    await repo.create_mailbox(
        workspace["id"],
        email="sam@okom.ai",
        display_name="Sam",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="sam@okom.ai",
        smtp_password="secret",
        daily_cap=10,
    )


async def statuses(sequence_id: str) -> dict[str, str]:
    from core import db

    rows = await db.fetch(
        "SELECT lead_id, status FROM enrollments WHERE sequence_id = $1", sequence_id
    )
    return {str(row["lead_id"]): row["status"] for row in rows}


async def test_the_review_lists_everyone_held_and_what_they_would_receive(
    clean_db: None, workspace: dict
) -> None:
    from api.services import sending as service
    from core.repositories import sequences as repo

    campaign, _, (first, second, sending) = await held_campaign(workspace)
    await held_campaign(workspace, people=1, prefix="other")
    await make_mailbox(workspace)
    await repo.release_held(campaign["id"], [sending])

    review = await service.review(campaign["id"], workspace["id"])

    people = {person["id"]: person for person in review["people"]}
    assert set(people) == {first, second}, "already sending, or another campaign's, is not asked"
    assert people[first]["data"]["contact_name"] == "Person p0"
    assert people[first]["current_step"] == 0
    assert [step["delay_days"] for step in review["steps"]["send"]] == [0, 3]
    assert review["mailbox"]["email"] == "sam@okom.ai"
    assert await repo.held_by_node(campaign["id"]) == {"send": 2}


async def test_deciding_sends_to_the_approved_and_declines_for_good(
    clean_db: None, workspace: dict
) -> None:
    from api.services import sending as service
    from core import db
    from core.repositories import sequences as repo

    campaign, sequence_id, (yes, no, later) = await held_campaign(workspace)
    await make_mailbox(workspace)

    result = await service.decide(campaign["id"], workspace["id"], approve=[yes], decline=[no])

    assert result == {"released": 1, "declined": 1}
    assert await statuses(sequence_id) == {yes: "active", no: "declined", later: "paused"}
    claimed = await repo.claim_due_enrollments(limit=10)
    assert [str(row["lead_id"]) for row in claimed] == [yes], "only the approved may send"
    assert await db.fetchval("SELECT stage FROM leads WHERE id = $1", no) == "rejected"
    events = await db.fetch(
        "SELECT lead_id, event_type FROM lead_events WHERE event_type LIKE 'send_%'"
    )
    assert {(str(e["lead_id"]), e["event_type"]) for e in events} == {
        (yes, "send_approved"),
        (no, "send_declined"),
    }

    # Starting everyone later, or the run enrolling them again, leaves the declined alone.
    assert await repo.release_paused(campaign["id"]) == 1
    await repo.enrol(
        workspace_id=workspace["id"], sequence_id=sequence_id, lead_id=no, status="paused"
    )
    assert (await statuses(sequence_id))[no] == "declined"
    assert await repo.declined_leads(sequence_id) == {no}
    counts = await repo.enrollment_counts(campaign["id"])
    assert (counts["declined"], counts["paused"], counts["active"]) == (1, 0, 2)


async def test_a_decision_only_reaches_this_campaigns_held_people(
    clean_db: None, workspace: dict
) -> None:
    from api.services import sending as service
    from core.errors import Conflict, ValidationError

    campaign, sequence_id, (a, b, c) = await held_campaign(workspace)
    _, other_sequence, (stranger,) = await held_campaign(workspace, people=1, prefix="other")

    with pytest.raises(ValidationError):
        await service.decide(campaign["id"], workspace["id"], approve=[a], decline=[a])
    with pytest.raises(Conflict):
        await service.decide(campaign["id"], workspace["id"], approve=[a], decline=[])
    # Declining sends nothing, so it needs no mailbox.
    declined = await service.decide(campaign["id"], workspace["id"], approve=[], decline=[b])
    assert declined == {"released": 0, "declined": 1}

    await make_mailbox(workspace)
    result = await service.decide(
        campaign["id"], workspace["id"], approve=[stranger, b], decline=[]
    )

    assert result == {"released": 0, "declined": 0}
    assert await statuses(sequence_id) == {a: "paused", b: "declined", c: "paused"}
    assert await statuses(other_sequence) == {stranger: "paused"}


async def test_a_declined_person_neither_blocks_nor_joins_a_restart(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import sequences as repo

    campaign, sequence_id, (done, declined) = await held_campaign(workspace, people=2)
    await repo.decline_held(campaign["id"], [declined])
    await db.execute(
        "UPDATE enrollments SET status = 'completed' WHERE sequence_id = $1 AND lead_id = $2",
        sequence_id,
        done,
    )

    assert await repo.restart_completed(campaign["id"]) == 1
    assert await statuses(sequence_id) == {done: "active", declined: "declined"}
