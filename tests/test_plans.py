"""The plan catalog: read-only, seeded by migration, no payment integration behind it."""

from __future__ import annotations

from tests.conftest import requires_db
from tests.test_api import client  # noqa: F401

pytestmark = [requires_db]


async def test_list_plans_returns_the_seeded_catalog_in_order() -> None:
    from core.billing import plans

    rows = await plans.list_plans()

    assert [row["key"] for row in rows] == ["free", "growth", "scale"]

    free = rows[0]
    assert free["name"] == "Free"
    assert float(free["monthly_price_usd"]) == 0
    assert free["credit_allowance"] == 100_000
    assert free["mailbox_limit"] == 1
    assert free["topup_price_usd_per_1000"] is None

    growth = rows[1]
    assert float(growth["monthly_price_usd"]) == 49
    assert growth["credit_allowance"] == 1_000_000
    assert float(growth["topup_price_usd_per_1000"]) == 0.10

    scale = rows[2]
    assert float(scale["monthly_price_usd"]) == 199
    assert scale["credit_allowance"] == 5_000_000
    assert scale["mailbox_limit"] == 5


async def test_plans_endpoint_is_public_and_read_only(client) -> None:  # noqa: F811
    response = await client.get("/plans")

    assert response.status_code == 200
    body = response.json()
    assert [plan["key"] for plan in body] == ["free", "growth", "scale"]
    assert body[0]["description"].startswith("One real campaign")
