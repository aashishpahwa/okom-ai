"""Campaign spend tracking and per-campaign budget enforcement.

`campaigns.spent_credits` is a denormalised total that must never drift from the
credit-ledger/usage_events it summarises, and `budget_credits` is a hard cap the user set in
the UI -- both worthless unless something actually maintains and checks them. These tests
run the real code paths (`credits.record_usage`, `worker.handlers.campaign.run_node`)
against Postgres rather than asserting on mocks, since the property worth proving is that
the numbers in the `campaigns` row agree with the ledger under real concurrency-safe writes.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.billing import credits
from core.errors import BudgetExceeded
from core.nodes import handlers
from core.nodes.context import NodeContext
from core.queue.queue import Job
from core.repositories import campaigns as campaigns_repo
from tests.conftest import requires_db
from worker.handlers.campaign import budget_guard, run_node

pytestmark = [requires_db]


async def make_campaign(workspace: dict, *, budget_credits: int = 0) -> str:
    campaign = await campaigns_repo.create(workspace["id"], "Test", "goal")
    if budget_credits:
        await campaigns_repo.update(campaign["id"], budget_credits=budget_credits)
    return campaign["id"]


async def charge_prior_results(workspace: dict, campaign_id: str, count: int = 1) -> int:
    """Put `count` results' worth of charges on a campaign. Returns the credits charged.

    A budget used to be measured against vendor spend, so a test could reach a cap just by
    metering calls. It is now measured against what the customer was actually charged, and
    only a delivered result charges them.

    Charges without a `lead_id`, deliberately. These tests assert on the leads a guarded node
    did or did not produce, so the helper must not leave leads of its own lying in the
    campaign. The per-lead unique index is partial (`WHERE lead_id IS NOT NULL`), so a
    null-lead charge is exactly the "prior spend" this needs and nothing more; the
    idempotency it skips is covered directly in tests/test_result_billing.py.
    """
    from core.billing import pricing

    price = pricing.result_price(pricing.CONTACT_FOUND)
    await credits.grant(workspace["id"], price * count, reason="test")
    for _ in range(count):
        await credits.charge_result(workspace["id"], pricing.CONTACT_FOUND, campaign_id=campaign_id)
    return price * count


def node_job(workspace: dict, campaign_id: str, run_id: str, node_id: str) -> Job:
    return Job(
        id="test-job",
        workspace_id=workspace["id"],
        kind="campaign.node",
        payload={"campaign_id": campaign_id, "run_id": run_id, "node_id": node_id},
        status="running",
        attempts=1,
        max_attempts=5,
        run_at=datetime.now(UTC),
    )


async def start_single_node_run(workspace: dict, campaign_id: str) -> dict:
    """A run whose frontier is one cheap, unmetered node (seed_input).

    A blueprint must end in a terminal action node (enroll_sequence is the only one), so
    "seq" exists to satisfy validation; the tests below only ever execute "seed" and check
    what happened to it, never touching a mailbox or a provider.
    """
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    return await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])


# ─── spent_credits tracking ───────────────────────────────────────────────────


async def test_cost_credits_tracks_a_real_run(clean_db: None, workspace: dict) -> None:
    """Several metered operations across a run must sum into campaigns.cost_credits.

    Into cost, not spend: vendor calls are what the run cost us, and the customer is charged
    for delivered results instead. A balance that moved here would be billing them twice.
    """
    from core import db

    campaign_id = await make_campaign(workspace)

    ctx1 = NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id="run",
        node_id="verify_1",
        kind="verify_email",
        config={},
        input_lead_ids=[],
    )
    ctx2 = NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id="run",
        node_id="verify_2",
        kind="verify_email",
        config={},
        input_lead_ids=[],
    )

    # ctx_meter is the real helper verify_email uses once a vendor is configured -- this
    # exercises the same credits.record_usage() call a live run would make, just without
    # a real vendor HTTP round trip.
    await handlers.ctx_meter(ctx1)
    await handlers.ctx_meter(ctx1)
    await handlers.ctx_meter(ctx2)

    campaign = await campaigns_repo.get(campaign_id)
    usage_total = await db.fetchval(
        "SELECT coalesce(sum(credits), 0) FROM usage_events WHERE campaign_id = $1", campaign_id
    )

    assert campaign["cost_credits"] > 0
    assert campaign["cost_credits"] == usage_total
    assert campaign["spent_credits"] == 0, "metering must not charge the customer"
    assert await credits.balance(workspace["id"]) == 1000, "and must not move their balance"


async def test_cost_credits_ignores_operations_without_a_campaign(
    clean_db: None, workspace: dict
) -> None:
    """Onboarding-style calls (no campaign yet) must not corrupt some other campaign's total."""
    campaign_id = await make_campaign(workspace)

    await credits.record_usage(workspace["id"], "tavily", "search", units=1)  # no campaign_id

    campaign = await campaigns_repo.get(campaign_id)
    assert campaign["cost_credits"] == 0


# ─── budget_guard ──────────────────────────────────────────────────────────────


async def test_budget_guard_allows_an_uncapped_campaign(clean_db: None, workspace: dict) -> None:
    campaign_id = await make_campaign(workspace)  # budget_credits defaults to 0 = uncapped
    await credits.record_usage(workspace["id"], "reoon", "verify", units=1, campaign_id=campaign_id)

    await budget_guard(campaign_id)  # must not raise


async def test_budget_guard_trips_once_spent_reaches_the_cap(
    clean_db: None, workspace: dict
) -> None:
    campaign_id = await make_campaign(workspace, budget_credits=1)
    await charge_prior_results(workspace, campaign_id)

    with pytest.raises(BudgetExceeded) as exc:
        await budget_guard(campaign_id)

    assert exc.value.campaign_id == campaign_id
    assert exc.value.cap == 1


# ─── run_node wiring ────────────────────────────────────────────────────────────


async def test_a_campaign_under_budget_runs_unaffected(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace, budget_credits=1000)
    run = await start_single_node_run(workspace, campaign_id)

    result = await run_node(node_job(workspace, campaign_id, run["id"], "seed"))

    assert result.get("leads_out") == 1
    assert len(await leads_repo.list_for_campaign(campaign_id)) == 1

    # The node ran normally and handed off to its child (enroll_sequence) rather than
    # being blocked -- the run stays running, not paused.
    node_runs = {r["node_id"]: r for r in await campaigns_repo.node_runs(run["id"])}
    assert node_runs["seed"]["status"] == "completed"
    updated_run = await campaigns_repo.get_run(run["id"])
    assert updated_run["status"] == "running"
    updated_campaign = await campaigns_repo.get(campaign_id)
    assert updated_campaign["status"] == "running"


async def test_budget_reached_inside_a_refilling_node_pauses_run(workspace, monkeypatch):
    campaign_id = await make_campaign(workspace, budget_credits=1)
    run = await start_single_node_run(workspace, campaign_id)

    async def consume_then_refill(ctx):
        await charge_prior_results(workspace, campaign_id)
        await budget_guard(ctx.campaign_id)
        raise AssertionError("Refill must not run after the budget is reached")

    monkeypatch.setitem(handlers.HANDLERS, "seed_input", consume_then_refill)
    output = await run_node(node_job(workspace, campaign_id, run["id"], "seed"))
    assert output["paused"] is True
    assert (await campaigns_repo.get_run(run["id"]))["status"] == "paused"
    nodes = {n["node_id"]: n for n in await campaigns_repo.node_runs(run["id"])}
    assert nodes["seed"]["status"] == "pending"
    assert nodes["seq"]["status"] == "pending"


async def test_a_campaign_stops_at_budget(clean_db: None, workspace: dict) -> None:
    """Once prior spend reaches the cap, the next node must not run -- the campaign pauses."""
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace, budget_credits=5)
    run = await start_single_node_run(workspace, campaign_id)

    # Simulate what an earlier node in this same run already delivered, and so charged.
    await charge_prior_results(workspace, campaign_id)

    result = await run_node(node_job(workspace, campaign_id, run["id"], "seed"))

    assert result.get("paused") is True

    # The guarded node must never have run: the pre-created monitor row remains pending.
    assert await leads_repo.list_for_campaign(campaign_id) == []
    node_runs = {row["node_id"]: row for row in await campaigns_repo.node_runs(run["id"])}
    assert node_runs["seed"]["status"] == "pending"
    assert node_runs["seed"]["started_at"] is None

    updated_run = await campaigns_repo.get_run(run["id"])
    assert updated_run["status"] == "paused"
    assert "budget" in updated_run["error"].lower()
    updated_campaign = await campaigns_repo.get(campaign_id)
    assert updated_campaign["status"] == "paused"


async def test_resuming_a_budget_paused_campaign_replays_the_blocked_node(
    clean_db: None, workspace: dict
) -> None:
    """Raising the cap and resuming must retry the node the guard blocked, not skip it."""
    campaign_id = await make_campaign(workspace, budget_credits=5)
    run = await start_single_node_run(workspace, campaign_id)

    await charge_prior_results(workspace, campaign_id)
    paused = await run_node(node_job(workspace, campaign_id, run["id"], "seed"))
    assert paused.get("paused") is True

    # The user raises the cap and hits Resume -- mirroring what POST .../resume does to the
    # run's status before re-enqueueing its unfinished frontier.
    from core import db

    await campaigns_repo.update(campaign_id, budget_credits=1_000_000)
    await db.execute("UPDATE campaign_runs SET status = 'running' WHERE id = $1", run["id"])
    await budget_guard(campaign_id)  # no longer trips

    from core.repositories import leads as leads_repo

    result = await run_node(node_job(workspace, campaign_id, run["id"], "seed"))
    assert result.get("leads_out") == 1
    assert len(await leads_repo.list_for_campaign(campaign_id)) == 1
    assert len(await leads_repo.list_for_campaign(campaign_id)) == 1
