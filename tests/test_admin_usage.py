"""The operator usage analyser, and the credit denomination it reports in.

Two things here would be expensive to get wrong. The first is that this endpoint reads
across every tenant, so the admin gate is the only thing between it and a data leak. The
second is arithmetic: this is the screen a result price gets set from, and a cost-per-result
that reads low is a price that cannot cover its own inputs.
"""

from __future__ import annotations

import os

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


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


async def _make_admin(email: str) -> None:
    from core import db

    await db.execute("UPDATE app_users SET is_admin = true WHERE lower(email) = $1", email.lower())


OPERATOR = "boss@acme.test"


async def test_usage_is_operator_only(client, clean_db: None) -> None:
    """A signed-in non-operator gets nothing. This route crosses tenant boundaries."""
    # The first request is what creates the account, so the flag can only be set after it.
    denied = await client.get("/admin/usage", headers={"X-Dev-User": OPERATOR})
    assert denied.status_code == 403

    await _make_admin(OPERATOR)
    allowed = await client.get("/admin/usage", headers={"X-Dev-User": OPERATOR})
    assert allowed.status_code == 200
    assert allowed.json()["totals"]["credits"] == 0


async def test_cost_per_result_divides_spend_by_what_came_out(
    client, workspace: dict[str, str]
) -> None:
    """The headline number: credits spent over results produced."""
    from core import db
    from core.billing import credits
    from core.repositories import campaigns as campaigns_repo

    campaign = await campaigns_repo.create(workspace["id"], "Pricing probe", "goal")

    # 900 credits of metered work.
    await credits.grant(workspace["id"], 10_000, reason="test")
    await credits.record_usage(
        workspace["id"],
        "tavily",
        "search",
        3,
        campaign_id=campaign["id"],
        node_id="find",
        credits=900,
    )

    # Three leads, two of which carry an address.
    for n, (stage, email) in enumerate(
        [("approved", "a@x.test"), ("approved", "b@x.test"), ("rejected", "")]
    ):
        await db.execute(
            """
            INSERT INTO leads (workspace_id, campaign_id, external_key, stage, email)
            VALUES ($1, $2, $3, $4, $5)
            """,
            workspace["id"],
            campaign["id"],
            f"lead-{n}",
            stage,
            email,
        )

    # An operator distinct from the workspace owner: this endpoint reads across tenants,
    # and the spend above belongs to somebody else's workspace.
    await client.get("/admin/usage", headers={"X-Dev-User": OPERATOR})
    await _make_admin(OPERATOR)

    response = await client.get("/admin/usage", headers={"X-Dev-User": OPERATOR})
    assert response.status_code == 200
    body = response.json()
    per_result = {row["result"]: row for row in body["cost_per_result"]}

    assert body["totals"]["credits"] == 900
    # Three discovered, two qualified, two with an address.
    assert per_result["leads_discovered"]["count"] == 3
    assert per_result["leads_discovered"]["credits_each"] == 300
    assert per_result["leads_qualified"]["count"] == 2
    assert per_result["leads_qualified"]["credits_each"] == 450
    assert per_result["contacts_found"]["credits_each"] == 450

    # Nothing was sent, so a cost per email is undefined -- not zero. Pricing off a zero
    # here is how a result price ends up below the cost of producing it.
    assert per_result["emails_sent"]["count"] == 0
    assert per_result["emails_sent"]["credits_each"] is None
    assert per_result["emails_sent"]["usd_each"] is None

    # Spend is attributed to the vendor that earned it and the step that caused it.
    assert body["by_operation"][0]["provider"] == "tavily"
    assert body["by_operation"][0]["credits"] == 900
    assert body["by_campaign"][0]["credits_per_qualified_lead"] == 450


async def test_stored_denomination_matches_the_code(clean_db: None) -> None:
    """`billing_denomination` and `pricing.CREDIT_USD` must move together.

    The migration rescales every stored balance when the credit changes value. If the
    constant were edited without one, every historical ledger row would silently change
    meaning while still reading as the same integer.
    """
    from core import db
    from core.billing import pricing

    stored = await db.fetchval("SELECT credit_usd FROM billing_denomination WHERE singleton")
    assert stored is not None, "the rescale migration has not been applied to this database"
    assert float(stored) == pricing.CREDIT_USD
