"""Tenant isolation, at both layers that enforce it.

The original back-office had `USING (true)` policies and a single owner; this platform is
multi-tenant on the open internet, so a leak between workspaces is the worst bug it could
have. Two independent mechanisms guard it and both are tested here:

  1. The repository layer (`require_member`), which is what actually protects API requests,
     because the API connects as an owner role that bypasses RLS.
  2. RLS itself, driven by the request-scoped `app.user_id` the API sets after verifying a
     Better Auth session. It is what contains the damage if a future feature ever hands a
     connection to a less trusted caller.
"""

from __future__ import annotations

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


async def _make_user(email_prefix: str) -> str:
    from core import db

    return str(
        await db.fetchval(
            "SELECT sync_auth_user($1, $2, $3)",
            f"auth_{email_prefix}",
            f"{email_prefix}@example.test",
            email_prefix.title(),
        )
    )


async def test_workspace_creation_is_atomic(clean_db: None) -> None:
    """Owner membership, credit grant and default brand all land, or none do."""
    from core import db
    from core.repositories import workspaces

    user = await _make_user("founder")
    ws = await workspaces.create("Acme Outreach", user, credit_grant=250)

    assert await workspaces.role_of(ws["id"], user) == "owner"
    # The returned row is read inside the same transaction, after the grant, so the caller
    # gets a workspace that already reflects its signup credits.
    assert ws["credit_balance"] == 250
    assert await db.fetchval("SELECT credit_balance FROM workspaces WHERE id = $1", ws["id"]) == 250

    brand = await db.fetchrow("SELECT * FROM workspace_brands WHERE workspace_id = $1", ws["id"])
    assert brand["is_default"] is True
    assert brand["research_status"] == "skipped"  # no website given
    assert brand["use_in_emails"] is True


async def test_website_at_signup_queues_research(clean_db: None) -> None:
    from core import db
    from core.repositories import workspaces

    user = await _make_user("founder2")
    ws = await workspaces.create("Koso", user, website_url="https://koso.ai")

    brand = await db.fetchrow(
        "SELECT website_url, research_status FROM workspace_brands WHERE workspace_id = $1",
        ws["id"],
    )
    assert brand["website_url"] == "https://koso.ai"
    assert brand["research_status"] == "pending"


async def test_slugs_do_not_collide(clean_db: None) -> None:
    from core.repositories import workspaces

    user = await _make_user("founder3")
    a = await workspaces.create("Acme", user)
    b = await workspaces.create("Acme", user)
    assert a["slug"] != b["slug"]


async def test_non_member_is_refused_by_repository(clean_db: None) -> None:
    from core.errors import Forbidden
    from core.repositories import workspaces

    owner = await _make_user("owner")
    outsider = await _make_user("outsider")
    ws = await workspaces.create("Private", owner)

    await workspaces.require_member(ws["id"], owner)  # fine

    with pytest.raises(Forbidden):
        await workspaces.require_member(ws["id"], outsider)


async def test_role_hierarchy_is_enforced(clean_db: None) -> None:
    from core.errors import Forbidden
    from core.repositories import workspaces

    owner = await _make_user("owner2")
    member = await _make_user("member2")
    ws = await workspaces.create("Roles", owner)
    await workspaces.add_member(ws["id"], member, role="member")

    assert await workspaces.require_member(ws["id"], member) == "member"

    with pytest.raises(Forbidden):
        await workspaces.require_member(ws["id"], member, minimum_role="admin")

    await workspaces.require_member(ws["id"], owner, minimum_role="owner")


async def test_last_owner_cannot_be_removed(clean_db: None) -> None:
    """A workspace with no owner is unmanageable and unrecoverable."""
    from core.errors import Conflict
    from core.repositories import workspaces

    owner = await _make_user("solo")
    ws = await workspaces.create("Solo", owner)

    with pytest.raises(Conflict):
        await workspaces.remove_member(ws["id"], owner)

    second = await _make_user("second-owner")
    await workspaces.add_member(ws["id"], second, role="owner")
    await workspaces.remove_member(ws["id"], owner)  # now allowed


async def test_rls_blocks_cross_workspace_reads(clean_db: None) -> None:
    """The database-level guard, exercised as an end user rather than the service role.

    Runs as the `authenticated` role with app.user_id bound to each user in turn, which
    is exactly the context the API establishes for a request.
    """
    from core import db
    from core.repositories import workspaces

    alice = await _make_user("alice")
    bob = await _make_user("bob")
    alice_ws = await workspaces.create("Alice Co", alice)
    bob_ws = await workspaces.create("Bob Co", bob)

    async def visible_workspaces(user_id: str) -> set[str]:
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE authenticated")
            await conn.execute(f"SET LOCAL app.user_id = '{user_id}'")
            rows = await conn.fetch("SELECT id FROM workspaces")
            return {str(r["id"]) for r in rows}

    assert await visible_workspaces(alice) == {alice_ws["id"]}
    assert await visible_workspaces(bob) == {bob_ws["id"]}


async def test_rls_blocks_cross_workspace_lead_reads(clean_db: None) -> None:
    """The one that matters commercially: one customer's lead list is another's asset."""
    from core import db
    from core.repositories import workspaces

    alice = await _make_user("alice2")
    bob = await _make_user("bob2")
    alice_ws = await workspaces.create("Alice Co", alice)
    bob_ws = await workspaces.create("Bob Co", bob)

    for ws_id, key in ((alice_ws["id"], "alice-lead"), (bob_ws["id"], "bob-lead")):
        campaign_id = await db.fetchval(
            "INSERT INTO campaigns (workspace_id, name) VALUES ($1, 'c') RETURNING id", ws_id
        )
        await db.execute(
            "INSERT INTO leads (workspace_id, campaign_id, external_key) VALUES ($1, $2, $3)",
            ws_id,
            campaign_id,
            key,
        )

    async with db.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL ROLE authenticated")
        await conn.execute(f"SET LOCAL app.user_id = '{alice}'")
        rows = await conn.fetch("SELECT external_key FROM leads")

    assert {r["external_key"] for r in rows} == {"alice-lead"}


async def test_rls_denies_self_granted_credits(clean_db: None) -> None:
    """An authenticated user must not be able to write their own ledger entries."""
    import asyncpg

    from core import db
    from core.repositories import workspaces

    user = await _make_user("greedy")
    ws = await workspaces.create("Greedy Co", user)

    with pytest.raises(asyncpg.PostgresError):
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE authenticated")
            await conn.execute(f"SET LOCAL app.user_id = '{user}'")
            await conn.execute(
                """
                INSERT INTO credit_ledger (workspace_id, delta, balance_after, reason)
                VALUES ($1, 1000000, 1000000, 'free money')
                """,
                ws["id"],
            )


async def test_rls_hides_other_workspaces_jobs(clean_db: None) -> None:
    from core import db
    from core.queue import queue
    from core.repositories import workspaces

    alice = await _make_user("alice3")
    bob = await _make_user("bob3")
    alice_ws = await workspaces.create("Alice Co", alice)
    bob_ws = await workspaces.create("Bob Co", bob)

    await queue.enqueue("test.a", {}, workspace_id=alice_ws["id"])
    await queue.enqueue("test.b", {}, workspace_id=bob_ws["id"])

    async with db.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL ROLE authenticated")
        await conn.execute(f"SET LOCAL app.user_id = '{alice}'")
        rows = await conn.fetch("SELECT kind FROM jobs")

    assert {r["kind"] for r in rows} == {"test.a"}
