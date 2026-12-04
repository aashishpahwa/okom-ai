"""Campaign endpoints end to end.

The architect chat needs a model key and is covered separately; everything else — saving a
blueprint, refusing an unaffordable run, and the human_review pause-and-resume — runs here
against a real database.
"""

from __future__ import annotations

import os

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]

LINK_BUILDING = {
    "nodes": [
        {
            "id": "seed",
            "kind": "seed_input",
            "config": {"values": ["https://blog.example.com/post"]},
            "inputs": [],
        },
        {
            "id": "find",
            "kind": "serp_discovery",
            "config": {"queries": ["sites like {{seed}}"]},
            "inputs": [],
        },
        {
            "id": "review",
            "kind": "human_review",
            "config": {"title": "Pick the sites"},
            "inputs": ["find"],
        },
        {
            "id": "research",
            "kind": "research_entity",
            "config": {"fields": [{"key": "recent_post", "description": "their latest post"}]},
            "inputs": ["review"],
        },
        {
            "id": "seq",
            "kind": "enroll_sequence",
            "config": {"steps": [{"label": "Intro", "delay_days": 0, "prompt": "ask for a link"}]},
            "inputs": ["research"],
        },
    ],
    "notes": "Link building",
}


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


async def test_initial_brief_seeds_persisted_chat_and_blueprint(client, monkeypatch) -> None:
    from core.agents.architect import ArchitectResult

    async def architect(_ctx, *, history, **kwargs):
        assert history == [{"role": "user", "content": "Find podcasts in my niche"}]
        return ArchitectResult(reply="Here is your campaign.", graph=LINK_BUILDING)

    # The architect is called from the service layer, which the router and the MCP
    # tools share.
    monkeypatch.setattr("api.services.campaigns.run_architect", architect)
    workspace = (await client.post("/workspaces", json={"name": "Acme"}, headers=as_user())).json()
    base = f"/workspaces/{workspace['id']}/campaigns"
    created = await client.post(
        base,
        json={"name": "Podcasts", "goal_prompt": "Find podcasts in my niche"},
        headers=as_user(),
    )
    assert created.status_code == 201
    campaign = created.json()
    response = await client.post(
        f"{base}/{campaign['id']}/chat",
        json={"message": campaign["goal_prompt"]},
        headers=as_user(),
    )
    assert response.status_code == 200, response.text
    history = (await client.get(f"{base}/{campaign['id']}/chat", headers=as_user())).json()
    assert [(turn["role"], turn["content"]) for turn in history] == [
        ("user", campaign["goal_prompt"]),
        ("assistant", "Here is your campaign."),
    ]
    detail = (await client.get(f"{base}/{campaign['id']}", headers=as_user())).json()
    assert detail["blueprint"]["id"] == response.json()["blueprint"]["id"]


async def test_the_architect_streams_its_steps_when_asked(client, monkeypatch) -> None:
    import json

    from core.agents.architect import ArchitectResult

    async def architect(_ctx, *, history, on_progress=None, **kwargs):
        await on_progress({"stage": "thinking", "message": "Reading your brief"})
        await on_progress({"stage": "drafted", "message": "Drafted 5 steps", "ok": True})
        return ArchitectResult(reply="Here is your campaign.", graph=LINK_BUILDING)

    monkeypatch.setattr("api.services.campaigns.run_architect", architect)
    workspace = (await client.post("/workspaces", json={"name": "Acme"}, headers=as_user())).json()
    base = f"/workspaces/{workspace['id']}/campaigns"
    campaign = (
        await client.post(
            base, json={"name": "Podcasts", "goal_prompt": "Find podcasts"}, headers=as_user()
        )
    ).json()
    streaming = {**as_user(), "Accept": "text/event-stream"}

    response = await client.post(
        f"{base}/{campaign['id']}/chat", json={"message": "Find podcasts"}, headers=streaming
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert [name for name, _ in events] == ["progress", "progress", "result"]
    assert events[1][1]["message"] == "Drafted 5 steps"
    # The result is the JSON body the plain call returns, and the design was saved.
    detail = (await client.get(f"{base}/{campaign['id']}", headers=as_user())).json()
    assert detail["blueprint"]["id"] == events[-1][1]["blueprint"]["id"]

    # A refusal before the architect starts is still a status code, not a streamed event.
    missing = await client.post(
        f"{base}/00000000-0000-0000-0000-000000000000/chat",
        json={"message": "Find podcasts"},
        headers=streaming,
    )
    assert missing.status_code == 404
    assert missing.json()["error"] == "NotFound"


async def setup_campaign(client, graph=None) -> tuple[str, str]:  # noqa: ANN001
    workspace = (await client.post("/workspaces", json={"name": "Acme"}, headers=as_user())).json()
    campaign = (
        await client.post(
            f"/workspaces/{workspace['id']}/campaigns",
            json={"name": "Links", "goal_prompt": "build links"},
            headers=as_user(),
        )
    ).json()

    response = await client.put(
        f"/workspaces/{workspace['id']}/campaigns/{campaign['id']}/blueprint",
        json={"graph": graph or LINK_BUILDING},
        headers=as_user(),
    )
    assert response.status_code == 200, response.text
    return workspace["id"], campaign["id"]


async def test_node_kinds_are_served_to_the_frontend(client) -> None:
    workspace = (await client.post("/workspaces", json={"name": "A"}, headers=as_user())).json()
    from core.providers.credentials import save

    await save(workspace["id"], "tavily", "test-key")

    response = await client.get(
        f"/workspaces/{workspace['id']}/campaigns/node-kinds", headers=as_user()
    )
    kinds = {k["kind"] for k in response.json()["kinds"]}

    assert "serp_discovery" in kinds
    assert "human_review" in kinds
    assert "enroll_sequence" in kinds


async def test_saving_a_blueprint_derives_the_lead_columns(client) -> None:
    """The lead table renders from this, so a campaign shape nobody coded for still works."""
    workspace_id, campaign_id = await setup_campaign(client)

    detail = (
        await client.get(f"/workspaces/{workspace_id}/campaigns/{campaign_id}", headers=as_user())
    ).json()

    keys = {f["key"] for f in detail["lead_schema"]}
    assert "recent_post" in keys, "the agent-invented column must become a table column"
    assert "domain" in keys
    assert detail["campaign"]["status"] == "ready"


async def test_invalid_blueprint_is_rejected(client) -> None:
    workspace_id, campaign_id = await setup_campaign(client)

    response = await client.put(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/blueprint",
        json={"graph": {"nodes": [{"id": "a", "kind": "nonsense", "config": {}, "inputs": []}]}},
        headers=as_user(),
    )
    assert response.status_code == 422
    assert "nonsense" in response.json()["message"]


async def test_blueprint_edits_create_versions(client) -> None:
    """A run pins its blueprint, so an edit must never mutate one in place."""
    from core.repositories import campaigns as repo

    workspace_id, campaign_id = await setup_campaign(client)
    await client.put(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/blueprint",
        json={"graph": LINK_BUILDING, "note": "second pass"},
        headers=as_user(),
    )

    versions = await repo.list_blueprints(campaign_id)
    assert [v["version"] for v in versions] == [2, 1]


async def test_estimate_reports_affordability(client) -> None:
    workspace_id, campaign_id = await setup_campaign(client)

    response = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/estimate?expected_leads=10",
        headers=as_user(),
    )
    body = response.json()

    # This graph discovers, researches and sends, but never finds a contact -- so it is
    # free to the customer even though it is not free to run. That gap is the billing model:
    # they are charged for delivered results, and vendor work is ours to pay for.
    assert body["total_credits"] == 0
    assert body["cost_credits"] > 0
    assert body["balance"] == 1000
    assert body["affordable"] is True


async def test_estimate_charges_for_the_step_that_delivers_contacts(client) -> None:
    """A graph that finds contacts is quoted for them, and only for them."""
    workspace_id, campaign_id = await setup_campaign(client)

    graph = {
        "nodes": [
            {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
            {"id": "contacts", "kind": "find_contact", "config": {}, "inputs": ["seed"]},
            {
                "id": "send",
                "kind": "enroll_sequence",
                "config": {"steps": [{"prompt": "Hi", "delay_days": 0}]},
                "inputs": ["contacts"],
            },
        ]
    }
    saved = await client.put(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/blueprint",
        json={"graph": graph},
        headers=as_user(),
    )
    assert saved.status_code == 200, saved.text

    response = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/estimate?expected_leads=10",
        headers=as_user(),
    )
    body = response.json()

    from core.billing import pricing

    assert body["total_credits"] == 10 * pricing.result_price(pricing.CONTACT_FOUND)
    assert list(body["per_node"]) == ["contacts"]


async def test_run_is_refused_only_when_one_result_cannot_be_paid_for(client) -> None:
    """A run pauses when the balance runs out, so it need not be affordable in full.

    The projection assumes every lead becomes a contact, which no campaign reaches, and
    refusing on it kept a new workspace from running anything larger than its grant. The
    graph has to be one that would actually charge them: a campaign that delivers no
    billable result costs the customer nothing, so there is nothing to be unable to afford.
    """
    from core.billing import credits, pricing

    workspace_id, campaign_id = await setup_campaign(client)
    price = pricing.result_price(pricing.CONTACT_FOUND)
    # Enough for a few contacts, nowhere near the projection for the target below.
    await credits.grant(workspace_id, price * 5, reason="test.topup")

    billable = {
        "nodes": [
            {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
            {"id": "contacts", "kind": "find_contact", "config": {}, "inputs": ["seed"]},
            {
                "id": "send",
                "kind": "enroll_sequence",
                "config": {"steps": [{"prompt": "Hi", "delay_days": 0}]},
                "inputs": ["contacts"],
            },
        ]
    }
    saved = await client.put(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/blueprint",
        json={"graph": billable},
        headers=as_user(),
    )
    assert saved.status_code == 200, saved.text

    # A target far beyond the balance starts anyway.
    estimate = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/estimate?expected_leads=1000",
        headers=as_user(),
    )
    assert estimate.status_code == 200, estimate.text
    body = estimate.json()
    assert body["total_credits"] > body["balance"]
    assert body["affordable"] is True
    assert body["result_price"] == price
    assert body["covers_results"] == body["balance"] // price

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=1000",
        headers=as_user(),
    )
    assert response.status_code == 200, response.text

    # With less than one contact's worth left there is nothing a run could deliver.
    balance = await credits.balance(workspace_id)
    await credits.debit(workspace_id, balance - price + 1, reason="test.drain")
    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=1",
        headers=as_user(),
    )
    assert response.status_code == 402
    assert response.json()["error"] == "InsufficientCredits"


async def test_run_enqueues_the_start_job(client) -> None:
    from core import db

    workspace_id, campaign_id = await setup_campaign(client)

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=5",
        headers=as_user(),
    )
    assert response.status_code == 200, response.text

    job = await db.fetchrow("SELECT kind, payload FROM jobs WHERE kind = 'campaign.start'")
    assert job is not None
    assert job["payload"]["campaign_id"] == campaign_id

    node_runs = await db.fetch(
        "SELECT node_id, kind, status, created_at, started_at, finished_at"
        " FROM node_runs WHERE run_id = $1 ORDER BY node_id",
        response.json()["run"]["id"],
    )
    assert {row["node_id"] for row in node_runs} == {node["id"] for node in LINK_BUILDING["nodes"]}
    assert all(row["status"] == "pending" for row in node_runs)
    assert all(row["created_at"] is not None for row in node_runs)
    assert all(row["started_at"] is None for row in node_runs)
    assert all(row["finished_at"] is None for row in node_runs)


async def test_activity_narrates_the_run(client) -> None:
    """The run log reads the meter's own rows back as sentences, newest first, and folds
    the two token rows of one model call into a single line."""
    from core import db
    from core.billing import credits

    workspace_id, campaign_id = await setup_campaign(client)

    before = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/activity", headers=as_user()
    )
    assert before.status_code == 200, before.text
    assert before.json() == {"run": None, "items": [], "credits": 0}

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=5",
        headers=as_user(),
    )
    assert response.status_code == 200, response.text
    run_id = response.json()["run"]["id"]

    await db.execute(
        "UPDATE node_runs SET status = 'running', started_at = now(), leads_in = 3"
        " WHERE run_id = $1 AND node_id = 'find'",
        run_id,
    )
    meter = dict(campaign_id=campaign_id, node_id="find")
    await credits.record_usage(
        workspace_id, "tavily", "search", 1, metadata={"query": "sites like ours"}, **meter
    )
    await credits.record_usage(
        workspace_id, "http", "fetch", 1, metadata={"url": "https://acme.test/about"}, **meter
    )
    await credits.record_usage(
        workspace_id, "openai", "input_tokens", 2, credits=2, metadata={"model": "m"}, **meter
    )
    await credits.record_usage(
        workspace_id, "openai", "output_tokens", 1, credits=3, metadata={"model": "m"}, **meter
    )

    response = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/activity", headers=as_user()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run"]["id"] == run_id
    assert body["run"]["status"] == "running"

    items = body["items"]
    titles = [item["title"] for item in items]
    # The vendor's model id is never what a customer reads; the run log says Okom AI.
    assert titles.count("Reasoned with Okom AI") == 1
    model = next(item for item in items if item["title"] == "Reasoned with Okom AI")
    assert model["credits"] == 5
    assert model["detail"] == ""
    assert model["node_title"] == "Search the web"

    search = next(item for item in items if item["title"] == "Searched the web")
    assert search["detail"] == "sites like ours"
    page = next(item for item in items if item["title"] == "Read a page")
    assert page["detail"] == "acme.test/about"

    started = next(item for item in items if item["kind"] == "node")
    assert started["node_id"] == "find"
    assert started["status"] == "running"
    assert started["detail"] == "3 leads in"

    assert body["credits"] == sum(item["credits"] for item in items if item["kind"] == "call")


async def test_campaign_detail_keeps_active_and_run_blueprints_distinct(client) -> None:
    """Execution state must stay attached to the immutable design the run started with."""
    workspace_id, campaign_id = await setup_campaign(client)
    started = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=5",
        headers=as_user(),
    )
    assert started.status_code == 200

    revised = {**LINK_BUILDING, "notes": "Revision made after the run started"}
    saved = await client.put(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/blueprint",
        json={"graph": revised},
        headers=as_user(),
    )
    assert saved.status_code == 200

    detail = (
        await client.get(f"/workspaces/{workspace_id}/campaigns/{campaign_id}", headers=as_user())
    ).json()
    assert detail["blueprint"]["version"] == 2
    assert detail["run_blueprint"]["version"] == 1
    assert detail["run"]["blueprint_id"] == detail["run_blueprint"]["id"]
    assert detail["run"]["started_at"] is not None
    assert detail["run"]["finished_at"] is None
    assert all("created_at" in node for node in detail["node_runs"])
    assert all("started_at" in node and "finished_at" in node for node in detail["node_runs"])


async def test_second_run_is_refused_while_one_is_live(client) -> None:
    workspace_id, campaign_id = await setup_campaign(client)

    first = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=5",
        headers=as_user(),
    )
    assert first.status_code == 200

    second = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=5",
        headers=as_user(),
    )
    assert second.status_code == 409


# ─── Pause and resume ────────────────────────────────────────────────────────

SEED_TO_SEQ = {
    "nodes": [
        {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
        {
            "id": "seq",
            "kind": "enroll_sequence",
            "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
            "inputs": ["seed"],
        },
    ]
}


async def test_resuming_a_run_that_finished_while_paused_reports_it_completed(client) -> None:
    """A node can finish after a manual pause landed mid-execution.

    `finish_if_done` withholds "completed" while the run is paused (see
    tests/test_execution.py for that race), which means a run can end up fully settled --
    every node done -- while still sitting at "paused". Resuming it re-walks the graph,
    finds nothing left to restart, and must still close the run out rather than leaving
    it "running" forever with no queued job left to ever finish it.
    """
    from core import db

    workspace_id, campaign_id = await setup_campaign(client, graph=SEED_TO_SEQ)

    run_response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/run?expected_leads=1",
        headers=as_user(),
    )
    assert run_response.status_code == 200, run_response.text
    run_id = run_response.json()["run"]["id"]

    # Every node already finished, but the run itself was paused before it could report
    # completed -- the state finish_if_done's own re-check is meant to leave behind.
    await db.execute(
        "UPDATE node_runs SET status = 'completed', finished_at = now() WHERE run_id = $1",
        run_id,
    )
    await db.execute("UPDATE campaign_runs SET status = 'paused' WHERE id = $1", run_id)
    await db.execute("UPDATE campaigns SET status = 'paused' WHERE id = $1", campaign_id)

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/resume", headers=as_user()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["restarted"] == []
    assert body["campaign"]["status"] == "completed"
    assert body["run"]["status"] == "completed"
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", campaign_id) == (
        "completed"
    )


# ─── The human_review gate ───────────────────────────────────────────────────


async def test_approval_resumes_the_branch_with_the_chosen_leads(client) -> None:
    """The heart of the product: the user picks, and only their picks continue."""
    from core import db
    from core.nodes.context import NodeContext
    from core.nodes.handlers import human_review
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    workspace_id, campaign_id = await setup_campaign(client)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])

    lead_ids = await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [{"external_key": f"site{i}.com", "domain": f"site{i}.com"} for i in range(4)],
    )

    await human_review(
        NodeContext(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            run_id=run["id"],
            node_id="review",
            kind="human_review",
            config={"title": "Pick"},
            input_lead_ids=lead_ids,
        )
    )

    pending = (
        await client.get(
            f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals", headers=as_user()
        )
    ).json()
    assert len(pending) == 1
    assert len(pending[0]["leads"]) == 4

    chosen = lead_ids[:2]
    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals/{pending[0]['id']}",
        json={"lead_ids": chosen, "approve": True},
        headers=as_user(),
    )
    assert response.json() == {"approved": 2, "rejected": 2}

    stages = {lead["id"]: lead["stage"] for lead in await leads_repo.get_many(lead_ids)}
    assert all(stages[lid] == "approved" for lid in chosen)
    assert all(stages[lid] == "rejected" for lid in lead_ids[2:])

    # The downstream node is now queued, carrying only the chosen leads.
    job = await db.fetchrow(
        "SELECT payload FROM jobs WHERE kind = 'campaign.node' AND payload->>'node_id' = 'research'"
    )
    assert job is not None, "resolving the approval must resume the branch"
    assert set(job["payload"]["lead_ids"]) == set(chosen)

    # The next node's inspector reads its "in" bucket from what this node emitted.
    stats = await db.fetchval(
        "SELECT stats FROM node_runs WHERE run_id = $1 AND node_id = 'review'", run["id"]
    )
    assert set(stats["emitted"]) == set(chosen)


async def test_approval_cannot_smuggle_in_foreign_leads(client) -> None:
    """A crafted request must not inject leads the approval never offered."""
    from core.nodes.context import NodeContext
    from core.nodes.handlers import human_review
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    workspace_id, campaign_id = await setup_campaign(client)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])

    offered = await leads_repo.upsert_many(
        workspace_id, campaign_id, [{"external_key": "offered.com"}]
    )
    outsider = await leads_repo.upsert_many(
        workspace_id, campaign_id, [{"external_key": "outsider.com"}]
    )

    await human_review(
        NodeContext(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            run_id=run["id"],
            node_id="review",
            kind="human_review",
            config={},
            input_lead_ids=offered,
        )
    )
    approvals = (
        await client.get(
            f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals", headers=as_user()
        )
    ).json()

    response = await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals/{approvals[0]['id']}",
        json={"lead_ids": offered + outsider, "approve": True},
        headers=as_user(),
    )
    assert response.json()["approved"] == 1, "only offered leads may be selected"


async def test_sequence_reports_the_effective_workspace_mailbox(client) -> None:
    """A null sequence assignment still sends through the first active workspace mailbox."""
    from core.repositories import sequences as sequences_repo

    workspace_id, campaign_id = await setup_campaign(client)
    mailbox = await sequences_repo.create_mailbox(
        workspace_id,
        email="sender@example.test",
        display_name="Sender",
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_username="sender@example.test",
        smtp_password="test-password",
        start_warmup=False,
    )
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        node_id="seq",
        steps=[{"label": "Intro", "delay_days": 0, "prompt": "Say hello"}],
    )
    url = f"/workspaces/{workspace_id}/campaigns/{campaign_id}/sequences"

    fallback = (await client.get(url, headers=as_user())).json()[0]
    assert fallback["mailbox_email"] == "sender@example.test"
    assert fallback["mailbox_is_fallback"] is True

    await sequences_repo.attach_mailbox(sequence_id, mailbox["id"])
    assigned = (await client.get(url, headers=as_user())).json()[0]
    assert assigned["mailbox_email"] == "sender@example.test"
    assert assigned["mailbox_is_fallback"] is False


async def test_lead_endpoints_include_every_enrollment_state(client) -> None:
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    workspace_id, campaign_id = await setup_campaign(client)
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        node_id="seq",
        steps=[
            {"label": "Intro", "delay_days": 0, "prompt": "Say hello"},
            {"label": "Follow up", "delay_days": 2, "prompt": "Follow up"},
        ],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [
            {"external_key": "enrolled", "email": "enrolled@example.test"},
            {"external_key": "not-reached"},
        ],
    )
    enrollment_id = await sequences_repo.enrol(
        workspace_id=workspace_id,
        sequence_id=sequence_id,
        lead_id=lead_ids[0],
    )
    await sequences_repo.reschedule(enrollment_id, minutes=60, reason="mailbox_unavailable")

    url = f"/workspaces/{workspace_id}/campaigns/{campaign_id}/leads"
    page = (await client.get(url, headers=as_user())).json()
    rows = {lead["id"]: lead for lead in page["leads"]}
    assert rows[lead_ids[1]]["enrollments"] == []
    assert rows[lead_ids[0]]["enrollments"] == [
        {
            "id": enrollment_id,
            "sequence_id": sequence_id,
            "node_id": "seq",
            "sequence_name": "Sequence (seq)",
            "status": "active",
            "current_step": 0,
            "total_steps": 2,
            "next_run_at": rows[lead_ids[0]]["enrollments"][0]["next_run_at"],
            "stopped_reason": "mailbox_unavailable",
        }
    ]

    detail = (await client.get(f"{url}/{lead_ids[0]}", headers=as_user())).json()
    assert detail["lead"]["enrollments"] == rows[lead_ids[0]]["enrollments"]


async def test_campaign_stats_include_failed_enrollments(client) -> None:
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    workspace_id, campaign_id = await setup_campaign(client)
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        node_id="seq",
        steps=[{"label": "Intro", "delay_days": 0, "prompt": "Say hello"}],
    )
    lead_id = (
        await leads_repo.upsert_many(
            workspace_id,
            campaign_id,
            [{"external_key": "failed", "email": "failed@example.test"}],
        )
    )[0]
    await sequences_repo.enrol(
        workspace_id=workspace_id,
        sequence_id=sequence_id,
        lead_id=lead_id,
        status="failed",
    )

    stats = (
        await client.get(
            f"/workspaces/{workspace_id}/campaigns/{campaign_id}/stats", headers=as_user()
        )
    ).json()
    assert stats["enrollments"]["total"] == 1
    assert stats["enrollments"]["failed"] == 1


async def test_sending_status_and_completed_restart_are_guarded(client) -> None:
    """The API exposes real lifecycle counts and only restarts an entirely completed set."""
    from core import db
    from core.repositories import leads as leads_repo
    from core.repositories import sequences as sequences_repo

    workspace_id, campaign_id = await setup_campaign(client)
    await sequences_repo.create_mailbox(
        workspace_id,
        email="sender@example.test",
        display_name="Sender",
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_username="sender@example.test",
        smtp_password="test-password",
        start_warmup=False,
    )
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        node_id="seq",
        steps=[{"label": "Intro", "delay_days": 0, "prompt": "Say hello"}],
    )
    lead_ids = await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [
            {"external_key": "one", "email": "one@example.test"},
            {"external_key": "two", "email": "two@example.test"},
        ],
    )
    first = await sequences_repo.enrol(
        workspace_id=workspace_id,
        sequence_id=sequence_id,
        lead_id=lead_ids[0],
        status="completed",
    )
    second = await sequences_repo.enrol(
        workspace_id=workspace_id,
        sequence_id=sequence_id,
        lead_id=lead_ids[1],
        status="replied",
    )
    base_url = f"/workspaces/{workspace_id}/campaigns/{campaign_id}/sending"

    status = (await client.get(base_url, headers=as_user())).json()
    assert status == {
        "total": 2,
        "active": 0,
        "paused": 0,
        "completed": 1,
        "replied": 1,
        "bounced": 0,
        "unsubscribed": 0,
        "failed": 0,
        "declined": 0,
        "has_mailbox": True,
    }
    assert (await client.post(f"{base_url}/restart", headers=as_user())).status_code == 409

    await db.execute("UPDATE enrollments SET status = 'completed' WHERE id = $1", second)
    restarted = await client.post(f"{base_url}/restart", headers=as_user())
    assert restarted.status_code == 200
    assert restarted.json() == {"restarted": 2}

    rows = await db.fetch(
        "SELECT id, status, current_step, stopped_reason FROM enrollments ORDER BY id"
    )
    assert {str(row["id"]) for row in rows} == {first, second}
    assert all(row["status"] == "active" for row in rows)
    assert all(row["current_step"] == 0 for row in rows)
    assert all(row["stopped_reason"] == "" for row in rows)
    assert (await client.post(f"{base_url}/restart", headers=as_user())).status_code == 409


async def test_approval_cannot_be_resolved_twice(client) -> None:
    from core.nodes.context import NodeContext
    from core.nodes.handlers import human_review
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    workspace_id, campaign_id = await setup_campaign(client)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])
    lead_ids = await leads_repo.upsert_many(workspace_id, campaign_id, [{"external_key": "a.com"}])

    await human_review(
        NodeContext(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            run_id=run["id"],
            node_id="review",
            kind="human_review",
            config={},
            input_lead_ids=lead_ids,
        )
    )
    approvals = (
        await client.get(
            f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals", headers=as_user()
        )
    ).json()
    url = f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals/{approvals[0]['id']}"

    assert (
        await client.post(url, json={"lead_ids": lead_ids}, headers=as_user())
    ).status_code == 200
    assert (
        await client.post(url, json={"lead_ids": lead_ids}, headers=as_user())
    ).status_code == 409


async def test_campaigns_are_scoped_to_their_workspace(client) -> None:
    workspace_id, campaign_id = await setup_campaign(client)

    other = (
        await client.post("/workspaces", json={"name": "Other"}, headers=as_user("bad@evil.test"))
    ).json()

    # A member of another workspace cannot read it through their own workspace path.
    response = await client.get(
        f"/workspaces/{other['id']}/campaigns/{campaign_id}", headers=as_user("bad@evil.test")
    )
    assert response.status_code == 404

    # Nor by addressing the owning workspace directly.
    response = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}", headers=as_user("bad@evil.test")
    )
    assert response.status_code == 403
