"""What a domain and an address teach every workspace, and how a send becomes a fact.

`domain_profiles` and `address_outcomes` are the two tables without a workspace_id, so
the properties worth proving are the ones Postgres enforces: an outcome is one row per
address however many sends there were, a delivery never overwrites a bounce, and a
pattern is counted per distinct address.
"""

from __future__ import annotations

from datetime import timedelta

from core.providers.verify import DomainProfile
from core.repositories import domains
from core.security import address_fingerprint
from tests.conftest import requires_db

pytestmark = requires_db


async def test_a_profile_round_trips_and_expires_but_keeps_its_patterns(clean_db: None) -> None:
    from core import db

    await domains.save_profile(
        DomainProfile(
            "acme.test",
            mx=["mx1.acme.test", "mx2.acme.test"],
            catch_all=True,
            provider="microsoft",
            negative_code=250,
        )
    )
    loaded = await domains.get_profile("acme.test")
    assert loaded is not None
    assert loaded.mx == ["mx1.acme.test", "mx2.acme.test"]
    assert (loaded.catch_all, loaded.provider, loaded.negative_code) == (True, "microsoft", 250)

    # A save that did not probe keeps the earlier verdict rather than blanking it.
    await domains.save_profile(
        DomainProfile("acme.test", mx=["mx1.acme.test"], provider="microsoft")
    )
    again = await domains.get_profile("acme.test")
    assert again is not None and again.catch_all is True and again.negative_code == 250

    await db.execute(
        "UPDATE domain_profiles SET patterns = '{\"flast\": 3}'::jsonb,"
        " resolved_at = now() - interval '40 days' WHERE domain = 'acme.test'"
    )
    stale = await domains.get_profile("acme.test")
    assert stale is not None
    assert stale.mx == [] and stale.catch_all is None, "expired network facts are not reused"
    assert stale.patterns == {"flast": 3}, "what deliveries taught is not expired by a TTL"
    assert await domains.get_profile("nobody.test") is None


async def test_outcomes_are_one_row_per_address_and_never_the_address(clean_db: None) -> None:
    from core import db

    assert await domains.record_outcome("Priya.Sharma@Acme.test", "delivered", pattern="first.last")
    assert await domains.record_outcome("priya.sharma@acme.test", "delivered", pattern="first.last")
    rows = await db.fetch("SELECT * FROM address_outcomes")
    assert len(rows) == 1
    assert rows[0]["fingerprint"] == address_fingerprint("priya.sharma@acme.test")
    assert "priya" not in str(dict(rows[0])).lower()
    assert (await domains.outcome_for("priya.sharma@acme.test"))["outcome"] == "delivered"
    assert await domains.outcome_for("nobody@acme.test") is None
    assert await domains.record_outcome("not-an-address", "delivered") is False


async def test_a_delivery_never_overwrites_a_bounce_or_a_reply(clean_db: None) -> None:
    await domains.record_outcome("gone@acme.test", "bounced", smtp_code=550)
    assert await domains.record_outcome("gone@acme.test", "delivered") is False
    assert (await domains.outcome_for("gone@acme.test"))["outcome"] == "bounced"

    await domains.record_outcome("ana@acme.test", "replied")
    assert await domains.record_outcome("ana@acme.test", "delivered") is False
    assert (await domains.outcome_for("ana@acme.test"))["outcome"] == "replied"

    # The other way round is newer truth: an address that delivered can die.
    await domains.record_outcome("sam@acme.test", "delivered")
    assert await domains.record_outcome("sam@acme.test", "bounced", smtp_code=550)
    assert (await domains.outcome_for("sam@acme.test"))["outcome"] == "bounced"


async def test_patterns_count_distinct_addresses_and_forget_the_ones_that_died(
    clean_db: None,
) -> None:
    await domains.record_outcome("priya.sharma@acme.test", "delivered", pattern="first.last")
    await domains.record_outcome("priya.sharma@acme.test", "replied", pattern="first.last")
    await domains.record_outcome("rahul.verma@acme.test", "delivered", pattern="first.last")
    await domains.record_outcome("ana@acme.test", "delivered", pattern="first")
    await domains.record_outcome("info@acme.test", "delivered")  # no pattern, no count

    profile = await domains.get_profile("acme.test")
    assert profile is not None
    assert profile.patterns == {"first.last": 2, "first": 1}
    assert profile.learned_patterns() == ["first.last"]

    await domains.record_outcome("rahul.verma@acme.test", "bounced", smtp_code=550)
    profile = await domains.get_profile("acme.test")
    assert profile is not None and profile.patterns == {"first.last": 1, "first": 1}


async def test_the_sweep_turns_old_unbounced_sends_into_deliveries_once(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    campaign = await campaigns_repo.create(workspace["id"], "C", "g")
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign["id"],
        [
            {
                "external_key": "priya",
                "email": "priya.sharma@acme.test",
                "contact_name": "Priya Sharma",
            },
            {"external_key": "fresh", "email": "new@acme.test", "contact_name": "New Person"},
            {"external_key": "dead", "email": "gone@acme.test", "contact_name": "Gone Person"},
        ],
    )
    addresses = ["priya.sharma@acme.test", "new@acme.test", "gone@acme.test"]
    for lead_id, address in zip(lead_ids, addresses, strict=True):
        await sequences_repo.record_message(
            workspace_id=workspace["id"],
            campaign_id=campaign["id"],
            enrollment_id=None,  # type: ignore[arg-type]
            lead_id=lead_id,
            mailbox_id=None,  # type: ignore[arg-type]
            step_number=1,
            to_email=address,
            from_email="me@okom.ai",
            subject="Hi",
            body_html="<p>Hi</p>",
            message_id=f"<{address}>",
        )
    # Two are old enough; the fresh one is inside the window. One bounced meanwhile.
    await db.execute(
        "UPDATE messages SET sent_at = now() - interval '4 days' WHERE to_email <> 'new@acme.test'"
    )
    await domains.record_outcome("gone@acme.test", "bounced", smtp_code=550)

    assert await domains.confirm_deliveries() == 1
    assert (await domains.outcome_for("priya.sharma@acme.test"))["outcome"] == "delivered"
    assert (await domains.outcome_for("gone@acme.test"))["outcome"] == "bounced"
    assert await domains.outcome_for("new@acme.test") is None
    profile = await domains.get_profile("acme.test")
    assert profile is not None and profile.patterns == {"first.last": 1}

    stamped = await db.fetch(
        "SELECT to_email FROM messages WHERE delivery_confirmed_at IS NOT NULL ORDER BY to_email"
    )
    assert [r["to_email"] for r in stamped] == ["gone@acme.test", "priya.sharma@acme.test"]
    assert await domains.confirm_deliveries() == 0, "each message is read once"

    assert await domains.confirm_deliveries(window=timedelta(seconds=0)) == 1
    assert (await domains.outcome_for("new@acme.test"))["outcome"] == "delivered"
