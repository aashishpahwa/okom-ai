"""The cracks a first tester finds in the deployed app, pinned so they stay closed.

Every case here was a real failure against the pilot at `0d89d67`: a 500 on the Team
page, a 500 on any mistyped id, a draft campaign that could be paused into a corner, a
campaign that could not be deleted once it had run, a suppression list that accepted an
empty row. Runs against a real database like the rest of the API suite.
"""

from __future__ import annotations

import os
import uuid

import pytest

from tests.conftest import requires_db
from tests.test_campaign_api import LINK_BUILDING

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


def as_user(handle: str = "sam@acme.test") -> dict[str, str]:
    return {"X-Dev-User": handle}


async def make_workspace(client, name: str = "Acme", user: str = "sam@acme.test") -> str:  # noqa: ANN001
    response = await client.post("/workspaces", json={"name": name}, headers=as_user(user))
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def make_campaign(client, workspace_id: str, graph=None) -> str:  # noqa: ANN001
    campaign = (
        await client.post(
            f"/workspaces/{workspace_id}/campaigns",
            json={"name": "Links", "goal_prompt": "build links"},
            headers=as_user(),
        )
    ).json()
    if graph is not None:
        response = await client.put(
            f"/workspaces/{workspace_id}/campaigns/{campaign['id']}/blueprint",
            json={"graph": graph},
            headers=as_user(),
        )
        assert response.status_code == 200, response.text
    return campaign["id"]


# ─── Members ─────────────────────────────────────────────────────────────────


async def test_members_list_serialises_user_ids(client) -> None:
    """The one call the Team page makes returned a 500: asyncpg's UUID is not a str."""
    workspace_id = await make_workspace(client)
    me = (await client.get("/me", headers=as_user())).json()

    response = await client.get(f"/workspaces/{workspace_id}/members", headers=as_user())
    assert response.status_code == 200, response.text
    members = response.json()
    assert [m["user_id"] for m in members] == [me["id"]]
    assert members[0]["role"] == "owner"
    assert members[0]["email"] == "sam@acme.test"


async def test_removing_someone_who_is_not_a_member_is_404(client) -> None:
    workspace_id = await make_workspace(client)
    response = await client.delete(
        f"/workspaces/{workspace_id}/members/{uuid.uuid4()}", headers=as_user()
    )
    assert response.status_code == 404
    assert response.json()["error"] == "NotFound"


async def test_the_only_owner_cannot_be_removed(client) -> None:
    workspace_id = await make_workspace(client)
    me = (await client.get("/me", headers=as_user())).json()
    response = await client.delete(
        f"/workspaces/{workspace_id}/members/{me['id']}", headers=as_user()
    )
    assert response.status_code == 409


# ─── Ids ─────────────────────────────────────────────────────────────────────


async def test_malformed_ids_are_404_not_500(client) -> None:
    """A pasted link with a typo used to reach asyncpg and die with no CORS headers."""
    workspace_id = await make_workspace(client)

    for path in (
        "/workspaces/not-a-uuid",
        f"/workspaces/{workspace_id}/campaigns/not-a-uuid",
        f"/workspaces/{workspace_id}/inbox?campaign_id=nope",
        f"/workspaces/{workspace_id}/inbox/nope/thread",
        f"/workspaces/{workspace_id}/brand/nope",
    ):
        response = await client.get(path, headers=as_user())
        if response.status_code == 405:
            continue
        assert response.status_code == 404, f"{path}: {response.status_code} {response.text}"
        assert response.json()["error"] == "NotFound"


# ─── Workspace settings ──────────────────────────────────────────────────────


async def test_unknown_timezone_is_rejected(client) -> None:
    """The send tick falls back to UTC on a zone it cannot load, silently. Refuse it here."""
    workspace_id = await make_workspace(client)

    bad = await client.patch(
        f"/workspaces/{workspace_id}", json={"timezone": "Mars/Base"}, headers=as_user()
    )
    assert bad.status_code == 422
    assert "Mars/Base" in bad.json()["message"]

    good = await client.patch(
        f"/workspaces/{workspace_id}",
        json={"timezone": "Europe/Lisbon", "send_window_start": 8, "send_window_end": 18},
        headers=as_user(),
    )
    assert good.status_code == 200, good.text
    assert good.json()["timezone"] == "Europe/Lisbon"
    assert good.json()["send_window_start"] == 8


async def test_overview_carries_inbox_counts(client) -> None:
    """The sidebar badge counted leads at stage `replied`, which never went down."""
    from core.repositories import replies

    workspace_id = await make_workspace(client)
    url = f"/workspaces/{workspace_id}/overview"
    assert (await client.get(url, headers=as_user())).json()["inbox"] == {"unread": 0, "waiting": 0}

    stored = await replies.record_inbound(
        workspace_id=workspace_id,
        from_email="buyer@example.test",
        to_email="sam@acme.test",
        subject="Re: hello",
        body_html="<p>Tell me more</p>",
    )
    assert stored is not None
    assert (await client.get(url, headers=as_user())).json()["inbox"] == {"unread": 1, "waiting": 0}

    read = await client.post(
        f"/workspaces/{workspace_id}/inbox/{stored['id']}/read", headers=as_user()
    )
    assert read.status_code == 204
    assert (await client.get(url, headers=as_user())).json()["inbox"] == {"unread": 0, "waiting": 0}


# ─── Campaign lifecycle ──────────────────────────────────────────────────────


async def test_only_a_running_campaign_can_be_paused(client) -> None:
    """Pausing a draft flipped it to paused; resume then refused because nothing had run."""
    workspace_id = await make_workspace(client)
    campaign_id = await make_campaign(client, workspace_id, LINK_BUILDING)
    base = f"/workspaces/{workspace_id}/campaigns/{campaign_id}"

    paused = await client.post(f"{base}/pause", headers=as_user())
    assert paused.status_code == 409
    detail = (await client.get(base, headers=as_user())).json()
    assert detail["campaign"]["status"] != "paused"

    run = await client.post(f"{base}/run?expected_leads=5", headers=as_user())
    assert run.status_code == 200, run.text
    paused = await client.post(f"{base}/pause", headers=as_user())
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"


async def test_a_campaign_that_has_run_can_be_deleted(client) -> None:
    """Runs point at blueprints with ON DELETE RESTRICT; the cascade order made this a 500."""
    from core import db

    workspace_id = await make_workspace(client)
    campaign_id = await make_campaign(client, workspace_id, LINK_BUILDING)
    base = f"/workspaces/{workspace_id}/campaigns/{campaign_id}"

    assert (await client.post(f"{base}/run?expected_leads=5", headers=as_user())).status_code == 200
    blocked = await client.delete(base, headers=as_user())
    assert blocked.status_code == 409  # running

    assert (await client.post(f"{base}/pause", headers=as_user())).status_code == 200
    deleted = await client.delete(base, headers=as_user())
    assert deleted.status_code == 204, deleted.text

    assert (await client.get(base, headers=as_user())).status_code == 404
    assert (
        await db.fetchval("SELECT count(*) FROM campaign_runs WHERE campaign_id = $1", campaign_id)
        == 0
    )
    assert (
        await db.fetchval("SELECT count(*) FROM node_runs WHERE campaign_id = $1", campaign_id) == 0
    )


async def test_reply_drafts_cannot_be_resolved_from_the_campaign(client) -> None:
    """A reply_draft approval has no run to advance; resolving it here half-processed it."""
    from core import db

    workspace_id = await make_workspace(client)
    campaign_id = await make_campaign(client, workspace_id, LINK_BUILDING)
    approval_id = await db.fetchval(
        """
        INSERT INTO approvals (workspace_id, campaign_id, node_id, kind, title, payload)
        VALUES ($1, $2, 'negotiator', 'reply_draft', 'Draft', '{}'::jsonb)
        RETURNING id
        """,
        workspace_id,
        campaign_id,
    )

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals/{approval_id}",
        json={"lead_ids": [], "approve": True},
        headers=as_user(),
    )
    assert response.status_code == 404
    assert await db.fetchval("SELECT status FROM approvals WHERE id = $1", approval_id) == "pending"


# ─── Leads export ────────────────────────────────────────────────────────────


async def test_export_honours_the_search_filter(client) -> None:
    """Searching down to 3 rows and clicking Export used to download every lead."""
    from core.repositories import leads as leads_repo

    workspace_id = await make_workspace(client)
    campaign_id = await make_campaign(client, workspace_id, LINK_BUILDING)
    await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [
            {"external_key": "acme", "email": "a@acme.test", "data": {"company": "Acme"}},
            {"external_key": "globex", "email": "b@globex.test", "data": {"company": "Globex"}},
        ],
    )
    base = f"/workspaces/{workspace_id}/campaigns/{campaign_id}/leads-export"

    everything = (await client.get(base, headers=as_user())).text.strip().splitlines()
    assert len(everything) == 3  # header + 2

    filtered = (await client.get(f"{base}?q=acme", headers=as_user())).text.strip().splitlines()
    assert len(filtered) == 2
    assert "acme" in filtered[1]


# ─── Suppressions ────────────────────────────────────────────────────────────


async def test_suppressions_are_validated_listed_and_removable(client) -> None:
    workspace_id = await make_workspace(client)
    base = f"/workspaces/{workspace_id}/suppressions"

    for body in ({}, {"email": "nope"}, {"domain": "not a domain"}):
        response = await client.post(base, json=body, headers=as_user())
        assert response.status_code == 422, (body, response.text)

    added = await client.post(
        base, json={"email": " Block@Example.com ", "note": "client"}, headers=as_user()
    )
    assert added.status_code == 201, added.text
    assert added.json()[0]["email"] == "block@example.com"
    assert added.json()[0]["reason"] == "manual"

    added = await client.post(base, json={"domain": "@Competitor.example"}, headers=as_user())
    assert added.status_code == 201
    listed = (await client.get(base, headers=as_user())).json()
    assert {(row["email"], row["domain"]) for row in listed} == {
        ("block@example.com", ""),
        ("", "competitor.example"),
    }

    # Another tenant cannot lift the block, and the id is not even acknowledged.
    other = await make_workspace(client, "Other", user="eve@other.test")
    foreign = await client.delete(
        f"/workspaces/{other}/suppressions/{listed[0]['id']}", headers=as_user("eve@other.test")
    )
    assert foreign.status_code == 404

    removed = await client.delete(f"{base}/{listed[0]['id']}", headers=as_user())
    assert removed.status_code == 204
    again = await client.delete(f"{base}/{listed[0]['id']}", headers=as_user())
    assert again.status_code == 404
    assert len((await client.get(base, headers=as_user())).json()) == 1


# ─── Mailboxes ───────────────────────────────────────────────────────────────


async def test_connecting_a_mailbox_returns_the_list_shape(client, monkeypatch) -> None:
    """The POST used to return a bare row without warmup_days or remaining_today."""

    async def accept(_credentials: dict) -> None:
        return None

    monkeypatch.setattr("api.routers.mailboxes.smtp.verify_credentials", accept)
    workspace_id = await make_workspace(client)

    response = await client.post(
        f"/workspaces/{workspace_id}/mailboxes",
        json={
            "email": "sam@acme-mail.com",
            "smtp_host": "smtp.acme.test",
            "smtp_password": "app-password",
            "daily_cap": 20,
        },
        headers=as_user(),
    )
    assert response.status_code == 201, response.text
    created = response.json()
    listed = (await client.get(f"/workspaces/{workspace_id}/mailboxes", headers=as_user())).json()

    assert set(created) == set(listed[0])
    assert created["warmup_days"] == 1
    assert created["remaining_today"] == listed[0]["remaining_today"]
    assert "smtp_password_encrypted" not in created
