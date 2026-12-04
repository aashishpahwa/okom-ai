"""The operator's daily credit allowance.

Three things worth pinning down in Postgres rather than in a mock: the grant reaches only
the workspaces the operator owns, it lands once per UTC day however often the tick runs,
and the tick keeps itself alive like the other schedulers.
"""

from __future__ import annotations

import uuid

from tests.conftest import requires_db

pytestmark = [requires_db]


async def _signed_in_user(email: str, *, admin: bool = False) -> str:
    from core import db

    user_id = str(
        await db.fetchval(
            "SELECT sync_auth_user($1, $2, $3)", f"auth_{uuid.uuid4().hex[:12]}", email, "Someone"
        )
    )
    if admin:
        await db.execute("UPDATE app_users SET is_admin = true WHERE id = $1", user_id)
    return user_id


async def test_daily_grant_reaches_owned_workspaces_only(clean_db: None) -> None:
    from core import db
    from core.billing import credits
    from core.repositories import admins, workspaces

    admin_id = await _signed_in_user("founder@koso.ai", admin=True)
    customer_id = await _signed_in_user("customer@acme.test")

    owned = await workspaces.create("Koso", admin_id, credit_grant=0)
    customer = await workspaces.create("Acme", customer_id, credit_grant=0)
    # The operator helps out inside the customer's workspace. That must not fund it.
    await workspaces.add_member(customer["id"], admin_id, role="admin")

    granted = await admins.grant_daily_credits(10_000)

    assert [(g["workspace_id"], g["credits"]) for g in granted] == [(owned["id"], 10_000)]
    assert await credits.balance(owned["id"]) == 10_000
    assert await credits.balance(customer["id"]) == 0

    row = await db.fetchrow(
        "SELECT reason, ref_type, ref_id, metadata FROM credit_ledger WHERE workspace_id = $1",
        owned["id"],
    )
    assert row["reason"] == admins.GRANT_REASON
    assert row["ref_type"] == "admin"
    assert str(row["ref_id"]) == admin_id
    assert row["metadata"]["email"] == "founder@koso.ai"
    assert len(row["metadata"]["day"]) == 10


async def test_nothing_is_granted_without_an_operator(clean_db: None) -> None:
    from core.repositories import admins, workspaces

    user_id = await _signed_in_user("customer@acme.test")
    await workspaces.create("Acme", user_id, credit_grant=0)

    assert await admins.grant_daily_credits(10_000) == []


async def test_daily_grant_lands_once_per_day(clean_db: None) -> None:
    from core import db
    from core.billing import credits
    from core.repositories import admins, workspaces

    admin_id = await _signed_in_user("founder@koso.ai", admin=True)
    ws = await workspaces.create("Koso", admin_id, credit_grant=0)

    assert len(await admins.grant_daily_credits(10_000)) == 1
    assert await admins.grant_daily_credits(10_000) == []
    assert await admins.grant_daily_credits(10_000) == []
    assert await credits.balance(ws["id"]) == 10_000

    # Yesterday's grant does not count as today's.
    await db.execute(
        "UPDATE credit_ledger SET created_at = created_at - interval '1 day'"
        " WHERE workspace_id = $1",
        ws["id"],
    )
    assert len(await admins.grant_daily_credits(10_000)) == 1
    assert await credits.balance(ws["id"]) == 20_000


async def test_zero_allowance_turns_the_grant_off(clean_db: None) -> None:
    from core.repositories import admins, workspaces

    admin_id = await _signed_in_user("founder@koso.ai", admin=True)
    await workspaces.create("Koso", admin_id, credit_grant=0)

    assert await admins.grant_daily_credits(0) == []


async def test_tick_grants_and_schedules_its_successor(clean_db: None) -> None:
    from core import db
    from core.billing import credits
    from core.queue import queue
    from core.repositories import workspaces
    from worker.handlers import admin_credits

    admin_id = await _signed_in_user("founder@koso.ai", admin=True)
    ws = await workspaces.create("Koso", admin_id, credit_grant=0)

    await admin_credits._schedule_next_tick(-1)  # noqa: SLF001 - seeding the loop, already due
    claimed = await queue.claim("worker-a", limit=5)
    assert [j.kind for j in claimed] == [admin_credits.TICK]

    result = await admin_credits.admin_credits_tick(claimed[0])

    assert result == {"granted": 1}
    assert await credits.balance(ws["id"]) > 0
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status = 'pending'", admin_credits.TICK
    )
    assert pending == 1, "each tick must queue its successor"


async def test_ensure_tick_is_idempotent(clean_db: None) -> None:
    from core import db
    from worker.handlers import admin_credits

    for _ in range(4):
        await admin_credits.ensure_admin_credits_scheduled()

    count = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')",
        admin_credits.TICK,
    )
    assert count == 1
