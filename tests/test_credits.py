"""Credit ledger correctness.

Because the platform owns the provider API keys, an overdraw is a direct bill to the
platform owner. These tests pin down the two invariants that protect that: a workspace can
never spend below its floor, and the denormalised balance always equals the ledger sum.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


async def test_signup_grant_is_recorded(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.billing import credits

    assert await credits.balance(workspace["id"]) == 1000

    row = await db.fetchrow(
        "SELECT delta, balance_after, reason FROM credit_ledger WHERE workspace_id = $1",
        workspace["id"],
    )
    assert row["delta"] == 1000
    assert row["balance_after"] == 1000
    assert row["reason"] == "signup_grant"


async def test_debit_reduces_balance_and_writes_ledger(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.billing import credits

    remaining = await credits.debit(workspace["id"], 250, reason="tavily.search")
    assert remaining == 750
    assert await credits.balance(workspace["id"]) == 750

    row = await db.fetchrow(
        "SELECT delta, balance_after FROM credit_ledger WHERE delta < 0 AND workspace_id = $1",
        workspace["id"],
    )
    assert row["delta"] == -250
    assert row["balance_after"] == 750


async def test_debit_beyond_balance_raises_and_changes_nothing(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.billing import credits
    from core.errors import InsufficientCredits

    with pytest.raises(InsufficientCredits) as exc:
        await credits.debit(workspace["id"], 5000, reason="too much")

    assert exc.value.required == 5000
    assert exc.value.balance == 1000

    # A refused debit must be a complete no-op, or a caller that catches the error and
    # continues would have been silently charged.
    assert await credits.balance(workspace["id"]) == 1000
    assert await db.fetchval("SELECT count(*) FROM credit_ledger WHERE delta < 0") == 0


async def test_concurrent_debits_cannot_overdraw(clean_db: None, workspace: dict) -> None:
    """The race a naive SELECT-then-UPDATE would lose.

    Balance is 1000. Twenty concurrent debits of 100 are attempted; exactly ten can
    succeed. Without the guard inside the UPDATE, all twenty would read a sufficient
    balance and the workspace would end at -1000.
    """
    from core.billing import credits
    from core.errors import InsufficientCredits

    async def spend() -> bool:
        try:
            await credits.debit(workspace["id"], 100, reason="concurrent")
            return True
        except InsufficientCredits:
            return False

    outcomes = await asyncio.gather(*(spend() for _ in range(20)))

    assert sum(outcomes) == 10, "exactly ten debits of 100 fit in a balance of 1000"
    assert await credits.balance(workspace["id"]) == 0
    assert await credits.balance(workspace["id"]) >= 0


async def test_balance_always_equals_ledger_sum(clean_db: None, workspace: dict) -> None:
    """The denormalised balance is a cache; this proves it cannot drift from its source."""
    from core import db
    from core.billing import credits
    from core.errors import InsufficientCredits

    async def churn(amount: int) -> None:
        with contextlib.suppress(InsufficientCredits):
            await credits.debit(workspace["id"], amount, reason="churn")

    await asyncio.gather(
        *(churn(37) for _ in range(15)),
        credits.grant(workspace["id"], 500, reason="topup"),
        *(churn(11) for _ in range(15)),
    )

    balance = await credits.balance(workspace["id"])
    ledger_sum = await db.fetchval(
        "SELECT coalesce(sum(delta), 0) FROM credit_ledger WHERE workspace_id = $1",
        workspace["id"],
    )
    assert balance == ledger_sum


async def test_record_usage_logs_cost_without_charging_the_customer(
    clean_db: None, workspace: dict
) -> None:
    """Metering is cost of goods. The customer is billed for results, not for calls."""
    from core import db
    from core.billing import credits

    cost = await credits.record_usage(
        workspace["id"], "tavily", "search", units=1, node_id="discovery_1"
    )

    assert cost == 200  # $0.02 a search at $0.0001 a credit, per the pricing table
    assert await credits.balance(workspace["id"]) == 1000, "recording a cost is not a charge"

    row = await db.fetchrow("SELECT * FROM usage_events WHERE workspace_id = $1", workspace["id"])
    assert row["provider"] == "tavily"
    assert row["operation"] == "search"
    assert row["credits"] == 200
    assert row["unit_kind"] == "search"
    assert row["node_id"] == "discovery_1"


async def test_llm_usage_persists_provider_and_model_identity(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.billing import credits, pricing

    explicit_free = pricing.Price("compatible-test", "input_tokens", 0, "1k_tokens", minimum=0)
    await credits.record_usage(
        workspace["id"],
        "compatible-test",
        "input_tokens",
        units=0.25,
        metadata={"model": "compatible-test-model"},
        explicit_price=explicit_free,
    )

    row = await db.fetchrow("SELECT * FROM usage_events WHERE workspace_id = $1", workspace["id"])
    assert row["provider"] == "compatible-test"
    assert row["metadata"]["model"] == "compatible-test-model"
    assert row["unit_kind"] == "1k_tokens"
    assert row["credits"] == 0


async def test_unpriced_operation_is_free_but_still_logged(clean_db: None, workspace: dict) -> None:
    """A pricing gap should show up in reporting, not take down a campaign."""
    from core import db
    from core.billing import credits

    charged = await credits.record_usage(workspace["id"], "mystery", "unknown_op", units=99)

    assert charged == 0
    assert await credits.balance(workspace["id"]) == 1000
    assert await db.fetchval("SELECT count(*) FROM usage_events") == 1


async def test_token_pricing_rounds_up(clean_db: None, workspace: dict) -> None:
    """Fractional credits must never round to zero, or many small calls become free."""
    from core.billing import credits, pricing

    # Below a whole credit, so the minimum carries it rather than the rate.
    assert pricing.credits_for("anthropic", "output_tokens", 0.001) == 1

    # 10 output tokens at 450 credits per 1k is 4.5, which rounds up rather than down.
    charged = await credits.record_usage(
        workspace["id"], "anthropic", "output_tokens", units=pricing.tokens_to_units(10)
    )
    assert charged == 5


async def test_ensure_affordable_guards_before_expensive_work(
    clean_db: None, workspace: dict
) -> None:
    from core.billing import credits
    from core.errors import InsufficientCredits

    await credits.ensure_affordable(workspace["id"], 900)  # fits

    with pytest.raises(InsufficientCredits):
        await credits.ensure_affordable(workspace["id"], 1200)


async def test_grant_rejects_non_positive_amounts(clean_db: None, workspace: dict) -> None:
    """Guards against a sign error turning a refund into a silent grant."""
    import asyncpg

    from core.billing import credits

    with pytest.raises(asyncpg.PostgresError):
        await credits.grant(workspace["id"], -100, reason="oops")


async def test_signup_grant_is_per_account_not_per_workspace(
    clean_db: None, workspace: dict
) -> None:
    """The grant welcomes an account once. A second workspace must not mint another one."""
    from core import db
    from core.billing import credits
    from core.repositories import workspaces

    second = await workspaces.create("Second Workspace", workspace["user_id"])

    assert await credits.balance(second["id"]) == 0
    assert (
        await db.fetchval(
            "SELECT count(*) FROM credit_ledger WHERE workspace_id = $1", second["id"]
        )
        == 0
    )
    # The first workspace's own balance is untouched by the second creation.
    assert await credits.balance(workspace["id"]) == 1000


async def test_signup_grant_is_independent_per_account(clean_db: None) -> None:
    """The per-account gate must not leak across accounts sharing nothing but a request."""
    from core import db
    from core.billing import credits
    from core.repositories import workspaces

    alice = str(await db.fetchval("SELECT sync_auth_user($1, $2)", "auth_alice", "alice@x.test"))
    bob = str(await db.fetchval("SELECT sync_auth_user($1, $2)", "auth_bob", "bob@x.test"))

    alice_ws = await workspaces.create("Alice Co", alice, credit_grant=500)
    bob_ws = await workspaces.create("Bob Co", bob, credit_grant=500)

    assert await credits.balance(alice_ws["id"]) == 500
    assert await credits.balance(bob_ws["id"]) == 500


async def test_explicit_zero_grant_does_not_burn_the_account_s_eligibility(
    clean_db: None,
) -> None:
    """An admin-created, zero-credit workspace must not spend the account's one real grant."""
    from core import db
    from core.billing import credits
    from core.repositories import workspaces

    user = str(await db.fetchval("SELECT sync_auth_user($1, $2)", "auth_zero", "zero@x.test"))

    first = await workspaces.create("No Credits", user, credit_grant=0)
    second = await workspaces.create("Real Signup", user)

    assert await credits.balance(first["id"]) == 0
    assert await credits.balance(second["id"]) == 1000
