"""Charging for results instead of for operations.

The model: vendor calls are our cost of goods and never touch a customer balance; a
delivered contact is what gets charged, once. Three properties keep that honest, and each
is expensive to get wrong in a different way.

  - Metering must not debit. If it does, the customer is paying twice.
  - A charge must be idempotent per lead. A resumed campaign re-runs its nodes, and a
    second bill for the same contact is the kind of error a customer finds before we do.
  - An unproductive campaign must be stopped. The balance used to be the brake; once vendor
    work stopped drawing on it, something else had to be.
"""

from __future__ import annotations

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


async def _campaign(workspace: dict[str, str]) -> dict:
    from core.repositories import campaigns as campaigns_repo

    return await campaigns_repo.create(workspace["id"], "Result billing", "goal")


async def test_metering_records_cost_without_charging_the_customer(
    clean_db: None, workspace: dict[str, str]
) -> None:
    """Vendor work is cost of goods. It must not move the balance."""
    from core.billing import credits

    campaign = await _campaign(workspace)
    before = await credits.balance(workspace["id"])

    cost = await credits.record_usage(
        workspace["id"], "tavily", "search", units=5, campaign_id=campaign["id"], node_id="find"
    )

    assert cost == 1000, "the operation still has a recorded cost"
    assert await credits.balance(workspace["id"]) == before, "but the customer was not charged"

    charged, incurred = await credits.campaign_billing(campaign["id"])
    assert incurred == 1000
    assert charged == 0


async def test_a_contact_is_charged_once_however_often_it_is_found(
    clean_db: None, workspace: dict[str, str]
) -> None:
    """The idempotency guarantee, which lives in the unique index rather than the caller."""
    from core import db
    from core.billing import credits, pricing

    campaign = await _campaign(workspace)
    lead_id = await db.fetchval(
        """
        INSERT INTO leads (workspace_id, campaign_id, external_key, stage, email)
        VALUES ($1, $2, 'lead-1', 'approved', 'a@x.test') RETURNING id
        """,
        workspace["id"],
        campaign["id"],
    )

    price = pricing.result_price(pricing.CONTACT_FOUND)
    # The shared fixture grants 1,000 credits, which is less than one contact costs now.
    await credits.grant(workspace["id"], price * 4, reason="test")
    before = await credits.balance(workspace["id"])

    first = await credits.charge_result(
        workspace["id"], pricing.CONTACT_FOUND, campaign_id=campaign["id"], lead_id=str(lead_id)
    )
    # A resumed run re-executing the same node against the same lead.
    second = await credits.charge_result(
        workspace["id"], pricing.CONTACT_FOUND, campaign_id=campaign["id"], lead_id=str(lead_id)
    )

    assert first == price
    assert second == 0, "a re-run must not bill the same contact twice"
    assert await credits.balance(workspace["id"]) == before - price

    rows = await db.fetchval("SELECT count(*) FROM result_events WHERE lead_id = $1", lead_id)
    assert rows == 1

    charged, _ = await credits.campaign_billing(campaign["id"])
    assert charged == price


async def test_a_workspace_that_cannot_pay_is_refused_rather_than_billed(
    clean_db: None, workspace: dict[str, str]
) -> None:
    """The result is not recorded as billed when the debit fails, so nothing is lost."""
    from core import db
    from core.billing import credits, pricing
    from core.errors import InsufficientCredits

    campaign = await _campaign(workspace)
    lead_id = await db.fetchval(
        """
        INSERT INTO leads (workspace_id, campaign_id, external_key, stage, email)
        VALUES ($1, $2, 'lead-broke', 'approved', 'b@x.test') RETURNING id
        """,
        workspace["id"],
        campaign["id"],
    )

    # Spend the balance down below one result.
    await db.execute("UPDATE workspaces SET credit_balance = $2 WHERE id = $1", workspace["id"], 10)

    with pytest.raises(InsufficientCredits):
        await credits.charge_result(
            workspace["id"],
            pricing.CONTACT_FOUND,
            campaign_id=campaign["id"],
            lead_id=str(lead_id),
        )

    # The claim rolled back with the debit, so the lead can still be billed once they top up.
    assert await db.fetchval("SELECT count(*) FROM result_events WHERE lead_id = $1", lead_id) == 0


async def test_an_unproductive_campaign_is_stopped(
    clean_db: None, workspace: dict[str, str]
) -> None:
    """Vendor cost no longer draws on the balance, so this guard is the only brake."""
    from core import db
    from core.config import get_settings
    from core.errors import UnprofitableCampaign
    from worker.handlers.campaign import budget_guard

    campaign = await _campaign(workspace)
    grace = get_settings().campaign_cost_grace_credits

    # Inside the grace amount: a campaign has to be allowed to research before it can
    # possibly have found anybody.
    await db.execute("UPDATE campaigns SET cost_credits = $2 WHERE id = $1", campaign["id"], grace)
    await budget_guard(campaign["id"])

    # Past it, with nothing delivered.
    await db.execute(
        "UPDATE campaigns SET cost_credits = $2 WHERE id = $1", campaign["id"], grace + 1
    )
    with pytest.raises(UnprofitableCampaign):
        await budget_guard(campaign["id"])

    # Earning lifts the ceiling proportionally, so a large productive run is not stopped.
    await db.execute("UPDATE campaigns SET spent_credits = $2 WHERE id = $1", campaign["id"], grace)
    await budget_guard(campaign["id"])


async def test_the_run_estimate_prices_results_not_operations(
    clean_db: None, workspace: dict[str, str]
) -> None:
    """What the user is quoted has to be what their balance is measured against."""
    from core.billing import pricing
    from core.nodes import registry

    graph = {
        "nodes": [
            {"id": "find", "kind": "find_contact"},
            {"id": "research", "kind": "research_entity"},
        ]
    }
    charge = registry.estimate_charge(graph, 10)
    cost = registry.estimate_cost(graph, 10)

    # Only the contact-finding step bills; research is ours to pay for.
    assert charge.total_credits == 10 * pricing.result_price(pricing.CONTACT_FOUND)
    assert set(charge.per_node) == {"find"}
    # And the two questions genuinely give different answers.
    assert cost.total_credits != charge.total_credits
