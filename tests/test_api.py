"""API surface, exercised end to end against a real database.

Uses AUTH_DEV_MODE with an X-Dev-User header rather than minting Better Auth JWTs, so these
tests cover routing, tenancy and the onboarding flow without standing up the auth service.
Token verification itself is covered separately in test_auth.py.
"""

from __future__ import annotations

import os

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


@pytest.fixture
async def client(clean_db: None):  # noqa: ANN201
    """An HTTP client bound to the app, with dev-mode auth enabled."""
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


def as_user(handle: str) -> dict[str, str]:
    return {"X-Dev-User": handle}


async def test_health_checks_the_database(client) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_unauthenticated_requests_are_rejected(client) -> None:
    response = await client.get("/workspaces")
    assert response.status_code == 401
    assert response.json()["error"] == "Unauthorized"


async def test_me_creates_the_identity_mirror_on_first_call(client) -> None:
    response = await client.get("/me", headers=as_user("sam@acme.test"))
    assert response.status_code == 200

    body = response.json()
    assert body["email"] == "sam@acme.test"
    assert body["id"]

    # Second call resolves to the same app_user rather than creating another.
    again = await client.get("/me", headers=as_user("sam@acme.test"))
    assert again.json()["id"] == body["id"]


async def test_create_workspace_grants_credits_and_a_brand(client) -> None:
    response = await client.post(
        "/workspaces", json={"name": "Acme Outreach"}, headers=as_user("sam@acme.test")
    )
    assert response.status_code == 201

    workspace = response.json()
    assert workspace["name"] == "Acme Outreach"
    assert workspace["role"] == "owner"
    assert workspace["credit_balance"] == 1000  # SIGNUP_CREDIT_GRANT, pinned in conftest

    brand = await client.get(
        f"/workspaces/{workspace['id']}/brand", headers=as_user("sam@acme.test")
    )
    assert brand.status_code == 200
    assert brand.json()["research_status"] == "skipped"  # no website supplied
    assert brand.json()["use_in_emails"] is True


async def test_an_operators_second_workspace_is_funded_before_its_first_job(client) -> None:
    """The welcome grant is once per account, so a second workspace opens at zero and the
    brand research queued at creation refused to run. An operator's daily allowance is
    applied at creation instead of waiting for the hourly tick."""
    from core import db
    from core.config import get_settings

    first = await client.post("/workspaces", json={"name": "One"}, headers=as_user("op@acme.test"))
    assert first.status_code == 201
    await db.execute("UPDATE app_users SET is_admin = true WHERE email = $1", "op@acme.test")

    second = await client.post(
        "/workspaces",
        json={"name": "Two", "website_url": "koso.ai"},
        headers=as_user("op@acme.test"),
    )
    assert second.status_code == 201, second.text
    assert second.json()["credit_balance"] == get_settings().admin_daily_credits

    # Idempotent per day: creating a third workspace does not top the second up again.
    await client.post("/workspaces", json={"name": "Three"}, headers=as_user("op@acme.test"))
    listing = await client.get("/workspaces", headers=as_user("op@acme.test"))
    balances = {w["name"]: w["credit_balance"] for w in listing.json()}
    assert balances["Two"] == get_settings().admin_daily_credits
    assert balances["Three"] == get_settings().admin_daily_credits


async def test_signup_with_website_queues_research(client) -> None:
    """The onboarding path: one field, then research runs in the background."""
    from core import db

    response = await client.post(
        "/workspaces",
        json={"name": "Koso", "website_url": "koso.ai"},
        headers=as_user("sam@acme.test"),
    )
    workspace = response.json()

    brand = (
        await client.get(f"/workspaces/{workspace['id']}/brand", headers=as_user("sam@acme.test"))
    ).json()
    assert brand["website_url"] == "https://koso.ai"  # bare domain was normalised
    assert brand["research_status"] == "pending"

    job = await db.fetchrow(
        "SELECT kind, payload, priority FROM jobs WHERE kind = 'brand.research'"
    )
    assert job is not None, "research must be queued, not run inline on the signup request"
    assert job["payload"]["brand_id"] == brand["id"]
    assert job["priority"] == 10


async def test_brand_edits_mark_the_profile_reviewed(client) -> None:
    workspace = (
        await client.post(
            "/workspaces",
            json={"name": "Acme", "website_url": "acme.test"},
            headers=as_user("sam@acme.test"),
        )
    ).json()
    brand = (
        await client.get(f"/workspaces/{workspace['id']}/brand", headers=as_user("sam@acme.test"))
    ).json()

    response = await client.patch(
        f"/workspaces/{workspace['id']}/brand/{brand['id']}",
        json={"summary": "We sell analytics to B2B SaaS teams.", "proof_points": ["400 customers"]},
        headers=as_user("sam@acme.test"),
    )
    assert response.status_code == 200

    updated = response.json()
    assert updated["summary"] == "We sell analytics to B2B SaaS teams."
    assert updated["proof_points"] == ["400 customers"]
    assert updated["source"] == "edited"


async def test_toggling_use_in_emails_does_not_mark_it_reviewed(client) -> None:
    """Turning the switch off is a preference, not a correction of the research."""
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()
    brand = (
        await client.get(f"/workspaces/{workspace['id']}/brand", headers=as_user("sam@acme.test"))
    ).json()

    response = await client.patch(
        f"/workspaces/{workspace['id']}/brand/{brand['id']}",
        json={"use_in_emails": False},
        headers=as_user("sam@acme.test"),
    )
    assert response.json()["use_in_emails"] is False
    assert response.json()["source"] == "auto"


async def test_other_users_cannot_reach_a_workspace(client) -> None:
    """The tenancy gate. The API bypasses RLS, so this must hold in the repository layer."""
    workspace = (
        await client.post(
            "/workspaces", json={"name": "Private"}, headers=as_user("owner@acme.test")
        )
    ).json()

    for path in ("", "/brand", "/members", "/credits"):
        response = await client.get(
            f"/workspaces/{workspace['id']}{path}", headers=as_user("outsider@evil.test")
        )
        assert response.status_code == 403, f"{path} leaked to a non-member"


async def test_workspace_list_is_scoped_to_the_caller(client) -> None:
    await client.post("/workspaces", json={"name": "Alice Co"}, headers=as_user("alice@a.test"))
    await client.post("/workspaces", json={"name": "Bob Co"}, headers=as_user("bob@b.test"))

    alice = (await client.get("/workspaces", headers=as_user("alice@a.test"))).json()
    assert [w["name"] for w in alice] == ["Alice Co"]


async def test_members_list_returns_the_owner(client) -> None:
    """Regression: the members query once returned a uuid where the response schema wanted
    a string, and pydantic answered the Team tab with a 500 instead of the list."""
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("owner@acme.test"))
    ).json()
    me = (await client.get("/me", headers=as_user("owner@acme.test"))).json()

    response = await client.get(
        f"/workspaces/{workspace['id']}/members", headers=as_user("owner@acme.test")
    )

    assert response.status_code == 200, response.text
    assert [(m["user_id"], m["email"], m["role"]) for m in response.json()] == [
        (me["id"], "owner@acme.test", "owner")
    ]


async def test_members_cannot_change_workspace_settings(client) -> None:
    from core.repositories import workspaces

    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("owner@acme.test"))
    ).json()

    member = (await client.get("/me", headers=as_user("member@acme.test"))).json()
    await workspaces.add_member(workspace["id"], member["id"], role="member")

    response = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"name": "Renamed"},
        headers=as_user("member@acme.test"),
    )
    assert response.status_code == 403

    allowed = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"name": "Renamed"},
        headers=as_user("owner@acme.test"),
    )
    assert allowed.status_code == 200
    assert allowed.json()["name"] == "Renamed"


async def test_any_window_the_clock_can_express_is_accepted(client) -> None:
    """Overnight and around the clock are choices, not mistakes.

    The scheduler reads an end before the start as a window that crosses midnight and two
    identical hours as no window at all, so neither can be rejected here.
    """
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()

    overnight = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"send_window_start": 20, "send_window_end": 4, "send_on_weekends": True},
        headers=as_user("sam@acme.test"),
    )
    assert overnight.status_code == 200
    assert overnight.json()["send_window_start"] == 20
    assert overnight.json()["send_window_end"] == 4
    assert overnight.json()["send_on_weekends"] is True

    around_the_clock = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"send_window_start": 0, "send_window_end": 0},
        headers=as_user("sam@acme.test"),
    )
    assert around_the_clock.status_code == 200
    assert around_the_clock.json()["send_window_end"] == 0


async def test_an_hour_off_the_clock_is_still_rejected(client) -> None:
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()

    response = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"send_window_start": 24},
        headers=as_user("sam@acme.test"),
    )
    assert response.status_code == 422


async def test_any_iana_timezone_is_accepted_but_a_typo_is_not(client) -> None:
    """A saved typo would send at the wrong hour forever, so it is caught at the edge."""
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()

    accepted = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"timezone": "Pacific/Auckland"},
        headers=as_user("sam@acme.test"),
    )
    assert accepted.status_code == 200
    assert accepted.json()["timezone"] == "Pacific/Auckland"

    rejected = await client.patch(
        f"/workspaces/{workspace['id']}",
        json={"timezone": "Europe/Berln"},
        headers=as_user("sam@acme.test"),
    )
    assert rejected.status_code == 422


async def test_credits_endpoint_shows_the_signup_grant(client) -> None:
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()

    response = await client.get(
        f"/workspaces/{workspace['id']}/credits", headers=as_user("sam@acme.test")
    )
    body = response.json()
    assert body["balance"] == 1000
    assert body["recent"][0]["reason"] == "signup_grant"


async def test_rerun_research_requires_a_website(client) -> None:
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()
    brand = (
        await client.get(f"/workspaces/{workspace['id']}/brand", headers=as_user("sam@acme.test"))
    ).json()

    response = await client.post(
        f"/workspaces/{workspace['id']}/brand/{brand['id']}/research",
        headers=as_user("sam@acme.test"),
    )
    assert response.status_code == 422

    await client.patch(
        f"/workspaces/{workspace['id']}/brand/{brand['id']}",
        json={"website_url": "acme.test"},
        headers=as_user("sam@acme.test"),
    )
    ok = await client.post(
        f"/workspaces/{workspace['id']}/brand/{brand['id']}/research",
        headers=as_user("sam@acme.test"),
    )
    assert ok.status_code == 200
    assert ok.json()["research_status"] == "pending"


async def test_brand_from_another_workspace_is_not_reachable(client) -> None:
    """Guards against using a known brand id to write into someone else's workspace."""
    victim = (
        await client.post("/workspaces", json={"name": "Victim"}, headers=as_user("victim@a.test"))
    ).json()
    victim_brand = (
        await client.get(f"/workspaces/{victim['id']}/brand", headers=as_user("victim@a.test"))
    ).json()

    attacker = (
        await client.post("/workspaces", json={"name": "Attacker"}, headers=as_user("bad@b.test"))
    ).json()

    response = await client.patch(
        f"/workspaces/{attacker['id']}/brand/{victim_brand['id']}",
        json={"summary": "pwned"},
        headers=as_user("bad@b.test"),
    )
    assert response.status_code == 404


# ─── Mailbox sending controls ────────────────────────────────────────────────


async def _mailbox_for(workspace_id: str, email: str) -> str:
    """A connected mailbox, written straight to the repository.

    The connect endpoint verifies credentials by logging in to a real SMTP server, which is
    the thing under test in test_sending.py rather than here.
    """
    from core.repositories import sequences as sequences_repo

    mailbox = await sequences_repo.create_mailbox(
        workspace_id,
        email=email,
        display_name="Sam",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username=email,
        smtp_password="secret",
        daily_cap=40,
        start_warmup=True,
    )
    return str(mailbox["id"])


async def test_a_mailbox_cap_and_warmup_can_be_changed_after_connecting(client) -> None:
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()
    mailbox_id = await _mailbox_for(workspace["id"], "sam@acme.test")

    response = await client.patch(
        f"/workspaces/{workspace['id']}/mailboxes/{mailbox_id}",
        json={"daily_cap": 120, "warmup_daily_increment": 20, "warmup": False},
        headers=as_user("sam@acme.test"),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["daily_cap"] == 120
    assert body["warmup_daily_increment"] == 20
    assert body["warmup_started_at"] is None
    assert body["remaining_today"] == 120, "with no ramp running, the whole cap is available"


async def test_a_mailbox_in_another_workspace_is_not_reachable(client) -> None:
    """A known mailbox id must not become a way to slow or pause someone else's sending."""
    victim = (
        await client.post("/workspaces", json={"name": "Victim"}, headers=as_user("victim@a.test"))
    ).json()
    victim_mailbox = await _mailbox_for(victim["id"], "victim@a.test")

    attacker = (
        await client.post("/workspaces", json={"name": "Attacker"}, headers=as_user("bad@b.test"))
    ).json()

    response = await client.patch(
        f"/workspaces/{attacker['id']}/mailboxes/{victim_mailbox}",
        json={"status": "paused"},
        headers=as_user("bad@b.test"),
    )
    assert response.status_code == 404


async def test_an_unknown_status_is_refused(client) -> None:
    """'error' is a state the sender reports, not one a user gets to set."""
    workspace = (
        await client.post("/workspaces", json={"name": "Acme"}, headers=as_user("sam@acme.test"))
    ).json()
    mailbox_id = await _mailbox_for(workspace["id"], "sam@acme.test")

    response = await client.patch(
        f"/workspaces/{workspace['id']}/mailboxes/{mailbox_id}",
        json={"status": "error"},
        headers=as_user("sam@acme.test"),
    )
    assert response.status_code == 422
