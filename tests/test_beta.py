"""The closed-beta gate, end to end.

Covers the things that would embarrass us if wrong: an uninvited account cannot get a
workspace while the gate is on, a code can be redeemed exactly once, the gate never locks
out someone a teammate already added, and the list of who applied is readable only by an
operator.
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
    os.environ["BETA_GATE_ENABLED"] = "true"

    from core.config import get_settings

    get_settings.cache_clear()

    import httpx

    from api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    os.environ.pop("BETA_GATE_ENABLED", None)
    get_settings.cache_clear()


def as_user(handle: str) -> dict[str, str]:
    return {"X-Dev-User": handle}


async def test_access_request_is_public_and_idempotent(client) -> None:
    from core.repositories import beta

    first = await client.post(
        "/beta/access-requests",
        json={"email": "Ada@Example.test", "company": "Example", "monthly_volume": "500 to 2000"},
    )
    assert first.status_code == 202
    assert first.json() == {"email": "ada@example.test", "status": "received"}

    # Re-applying refreshes details without creating a second row.
    again = await client.post(
        "/beta/access-requests", json={"email": "ada@example.test", "use_case": "B2B SaaS"}
    )
    assert again.status_code == 202

    rows = await beta.list_requests()
    assert len(rows) == 1
    assert rows[0]["company"] == "Example"
    assert rows[0]["use_case"] == "B2B SaaS"
    assert rows[0]["status"] == "pending"


async def test_malformed_address_is_rejected(client) -> None:
    response = await client.post("/beta/access-requests", json={"email": "not-an-address"})
    assert response.status_code == 422


async def test_uninvited_user_cannot_create_a_workspace(client) -> None:
    status = await client.get("/beta/status", headers=as_user("sam@acme.test"))
    assert status.json() == {"gated": True, "has_access": False}

    response = await client.post(
        "/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test")
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "beta_access_required"


async def test_invite_code_is_redeemed_once(client) -> None:
    from core.repositories import beta

    invited = await beta.invite("sam@acme.test")
    code = invited["invite_code"]
    assert code.startswith("OKOM-")

    wrong = await client.post(
        "/beta/redeem", json={"code": "OKOM-NOPE-NOPE-NOPE-NOPE"}, headers=as_user("sam@acme.test")
    )
    assert wrong.status_code == 404

    # Case-insensitive, and the response already reflects access.
    ok = await client.post(
        "/beta/redeem", json={"code": code.lower()}, headers=as_user("sam@acme.test")
    )
    assert ok.status_code == 200
    assert ok.json() == {"gated": True, "has_access": True}

    created = await client.post(
        "/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test")
    )
    assert created.status_code == 201

    # The same code cannot admit a second account.
    reuse = await client.post("/beta/redeem", json={"code": code}, headers=as_user("eve@acme.test"))
    assert reuse.status_code == 409

    # Re-inviting an address that already redeemed is refused rather than minting a spare.
    from core.errors import Conflict

    with pytest.raises(Conflict):
        await beta.invite("sam@acme.test")


async def test_existing_members_keep_access_without_a_code(client) -> None:
    """A teammate added by an owner never needs an invite of their own."""
    from core.repositories import beta, workspaces

    owner = (await client.get("/me", headers=as_user("owner@acme.test"))).json()["id"]
    teammate = (await client.get("/me", headers=as_user("teammate@acme.test"))).json()["id"]

    ws = await workspaces.create("Acme", owner, credit_grant=0)
    await workspaces.add_member(ws["id"], teammate, "member")

    assert await beta.has_access(teammate) is True
    status = await client.get("/beta/status", headers=as_user("teammate@acme.test"))
    assert status.json()["has_access"] is True

    # And the redeem endpoint refuses to burn a code on an account that is already in.
    spare = await beta.invite("someone-else@acme.test")
    response = await client.post(
        "/beta/redeem", json={"code": spare["invite_code"]}, headers=as_user("teammate@acme.test")
    )
    assert response.status_code == 409


async def test_gate_off_means_open_product(client) -> None:
    from core.config import get_settings

    os.environ["BETA_GATE_ENABLED"] = "false"
    get_settings.cache_clear()

    status = await client.get("/beta/status", headers=as_user("anyone@acme.test"))
    assert status.json() == {"gated": False, "has_access": True}

    response = await client.post(
        "/workspaces", json={"name": "Open"}, headers=as_user("anyone@acme.test")
    )
    assert response.status_code == 201


async def test_console_is_operator_only_and_counts_what_is_waiting(client) -> None:
    """Who can read the list, and how an operator learns there is something on it."""
    from core import db

    await client.post(
        "/beta/access-requests", json={"email": "hopeful@acme.test", "company": "Acme"}
    )

    # A signed-in account without the flag is refused all three routes and is told nothing
    # about the size of the queue.
    nosy = as_user("nosy@acme.test")
    me = (await client.get("/me", headers=nosy)).json()
    assert me["is_admin"] is False
    assert me["beta_pending"] == 0

    body = {"email": "hopeful@acme.test"}
    assert (await client.get("/beta/requests", headers=nosy)).status_code == 403
    assert (await client.post("/beta/requests/invite", json=body, headers=nosy)).status_code == 403
    assert (await client.post("/beta/requests/decline", json=body, headers=nosy)).status_code == 403

    # app_users is populated on login, so the operator signs in before being granted.
    boss = as_user("boss@acme.test")
    await client.get("/me", headers=boss)
    await db.execute(
        "UPDATE app_users SET is_admin = true WHERE lower(email) = $1", "boss@acme.test"
    )

    granted = (await client.get("/me", headers=boss)).json()
    assert granted["is_admin"] is True
    assert granted["beta_pending"] == 1

    listed = (await client.get("/beta/requests?status=pending", headers=boss)).json()
    assert [(r["email"], r["company"]) for r in listed] == [("hopeful@acme.test", "Acme")]

    invited = await client.post("/beta/requests/invite", json=body, headers=boss)
    assert invited.status_code == 200
    code = invited.json()["invite_code"]
    assert code.startswith("OKOM-")

    # Minting the code queues the email that carries it, in the same transaction, so an
    # applicant is never left with a code nobody told them about.
    from core.repositories.beta import INVITE_EMAIL_JOB

    queued = await db.fetch(
        "SELECT payload, status FROM jobs WHERE kind = $1 ORDER BY created_at", INVITE_EMAIL_JOB
    )
    assert [(j["payload"]["email"], j["payload"]["code"], j["status"]) for j in queued] == [
        ("hopeful@acme.test", code, "pending")
    ]

    # Acting on the request empties the queue, so the pill clears without a page reload
    # being the thing that fixes it.
    assert (await client.get("/me", headers=boss)).json()["beta_pending"] == 0


async def test_admin_emails_grants_the_flag_on_sign_in(client) -> None:
    """The bootstrap. Without it the first operator needs a shell on the deployed box."""
    from core.config import get_settings

    before = (await client.get("/me", headers=as_user("founder@okom.test"))).json()
    assert before["is_admin"] is False

    # Case and surrounding whitespace are not the operator's problem.
    os.environ["ADMIN_EMAILS"] = "Founder@Okom.test, someone-else@okom.test"
    get_settings.cache_clear()
    try:
        after = (await client.get("/me", headers=as_user("founder@okom.test"))).json()
        assert after["is_admin"] is True
        listed = await client.get("/beta/requests", headers=as_user("founder@okom.test"))
        assert listed.status_code == 200

        # The sign-in that flipped the flag asks the worker for today's grant right away,
        # once: a second request from the same operator does not queue another.
        from core import db
        from core.repositories.admins import DAILY_TICK

        await client.get("/me", headers=as_user("founder@okom.test"))
        due = await db.fetch(
            "SELECT run_at <= now() AS due FROM jobs WHERE kind = $1 AND status = 'pending'",
            DAILY_TICK,
        )
        assert [j["due"] for j in due] == [True]
    finally:
        os.environ.pop("ADMIN_EMAILS", None)
        get_settings.cache_clear()

    # Only ever grants: tidying the variable does not quietly lock the operator out.
    kept = (await client.get("/me", headers=as_user("founder@okom.test"))).json()
    assert kept["is_admin"] is True
