"""Why a step let a lead go, and where a person reads it.

Every deciding node records a `dropped` event as it decides; the inspector reads it back
per node and the run's dropped tab reads it grouped by step and reason. The wording is
one function, so the two cannot disagree.
"""

from __future__ import annotations

import pytest

from core.nodes import drops, handlers
from core.nodes.context import NodeContext
from tests.conftest import requires_db

# The API tests own the app client fixture; importing it here makes it available to
# the two tests below that go through the HTTP surface.
from tests.test_campaign_api import as_user, setup_campaign
from tests.test_campaign_api import client as client  # noqa: F401, PLC0414

# ─── Wording, no database ────────────────────────────────────────────────────


def test_describe_drop_says_a_known_reason_in_words_and_keeps_the_detail() -> None:
    assert drops.describe_drop("no_usable_email") == "no email address was found"
    assert (
        drops.describe_drop("below_fit_threshold", "scored 32 of 40. Sells hardware.")
        == "scored below the fit threshold: scored 32 of 40. Sells hardware."
    )


def test_describe_drop_never_returns_a_blank_line() -> None:
    """A reason nobody has worded yet reads as plain words, not as nothing."""
    assert drops.describe_drop("some_new_reason") == "some new reason"
    assert drops.describe_drop("") == "no reason recorded"


def test_the_model_is_named_okom_ai_in_front_of_a_customer() -> None:
    from core.providers.llm import OPENAI_DEFAULT_MODEL, display_model

    assert display_model(OPENAI_DEFAULT_MODEL) == "Okom AI"
    assert display_model("claude-sonnet-4-5") == "Okom AI"
    assert display_model("") == ""


# ─── Recorded by the nodes, read by the API ──────────────────────────────────


def _ctx(workspace: dict, campaign_id: str, run_id: str, kind: str, config: dict, ids: list[str]):
    return NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id=run_id,
        node_id=f"{kind}_1",
        kind=kind,
        config=config,
        input_lead_ids=ids,
    )


@requires_db
async def test_filter_and_dedupe_record_why_each_lead_was_dropped(
    clean_db: None, workspace: dict
) -> None:
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    campaign = await campaigns_repo.create(workspace["id"], "Test", "goal")
    campaign_id = campaign["id"]
    run_id = "00000000-0000-0000-0000-00000000aaaa"
    ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {"external_key": "a", "domain": "a.com", "employees": 10},
            {"external_key": "b", "domain": "b.com", "employees": 900},
            {"external_key": "c", "domain": "a.com", "employees": 12},
        ],
    )

    kept = await handlers.filter_rules(
        _ctx(
            workspace,
            campaign_id,
            run_id,
            "filter_rules",
            {"rules": [{"field": "employees", "op": "lt", "value": 100}]},
            ids,
        )
    )
    assert kept.lead_ids == [ids[0], ids[2]]

    deduped = await handlers.dedupe(
        _ctx(workspace, campaign_id, run_id, "dedupe", {"field": "domain"}, kept.lead_ids)
    )
    assert deduped.lead_ids == [ids[0]]

    by_filter = await drops.drops_for_node(run_id, "filter_rules_1", ids)
    assert set(by_filter) == {ids[1]}
    assert by_filter[ids[1]]["reason"] == "rule_failed"
    assert by_filter[ids[1]]["detail"] == "employees lt 100"
    assert by_filter[ids[1]]["label"] == "failed a filter rule"

    by_dedupe = await drops.drops_for_node(run_id, "dedupe_1", ids)
    assert set(by_dedupe) == {ids[2]}
    assert by_dedupe[ids[2]]["reason"] == "duplicate"
    assert by_dedupe[ids[2]]["detail"] == "same domain as an earlier lead: a.com"

    # The whole run, oldest step first, one row per lead per node.
    rows = await drops.drops_for_run(campaign_id, run_id)
    assert [(r["node_id"], r["lead_id"]) for r in rows] == [
        ("filter_rules_1", ids[1]),
        ("dedupe_1", ids[2]),
    ]
    # Another run's drops are not this run's.
    assert await drops.drops_for_run(campaign_id, "00000000-0000-0000-0000-00000000bbbb") == []


@requires_db
async def test_a_replayed_node_updates_the_reason_rather_than_listing_the_lead_twice(
    clean_db: None, workspace: dict
) -> None:
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    campaign = await campaigns_repo.create(workspace["id"], "Test", "goal")
    ids = await leads_repo.upsert_many(
        workspace["id"], campaign["id"], [{"external_key": "a", "domain": "a.com"}]
    )
    run_id = "00000000-0000-0000-0000-00000000aaaa"
    await drops.record_drop(
        workspace["id"], ids[0], run_id=run_id, node_id="n", reason="rule_failed", detail="x"
    )
    await drops.record_drop(
        workspace["id"], ids[0], run_id=run_id, node_id="n", reason="duplicate", detail="y"
    )

    rows = await drops.drops_for_run(campaign["id"], run_id)
    assert [(r["reason"], r["detail"]) for r in rows] == [("duplicate", "y")]


@requires_db
async def test_the_inspector_and_the_dropped_tab_read_the_recorded_reasons(client) -> None:
    """The API answers "which 2 and why" from the events, not by guessing from the lead."""
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    workspace_id, campaign_id = await setup_campaign(
        client,
        graph={
            "nodes": [
                {
                    "id": "seed",
                    "kind": "seed_input",
                    "config": {"values": ["a.com", "b.com", "c.com"]},
                    "inputs": [],
                },
                {
                    "id": "pick",
                    "kind": "filter_rules",
                    "config": {"rules": [{"field": "domain", "op": "eq", "value": "a.com"}]},
                    "inputs": ["seed"],
                },
                {
                    "id": "send",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"prompt": "Hi", "delay_days": 0}]},
                    "inputs": ["pick"],
                },
            ]
        },
    )
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])

    ids = await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [
            {"external_key": d, "domain": d, "company_gate_reason": "Clear fit."}
            for d in ("a.com", "b.com", "c.com")
        ],
    )
    # start_run seeds a pending node_run per node; play the first two as finished.
    for node_id, out in (("seed", ids), ("pick", ids[:1])):
        await db.execute(
            """
            UPDATE node_runs SET status = 'completed', leads_in = $3, leads_out = $4,
                                 stats = $5::jsonb
            WHERE run_id = $1 AND node_id = $2
            """,
            run["id"],
            node_id,
            len(ids) if node_id == "pick" else 0,
            len(out),
            {"emitted": out},
        )
    await drops.record_drops(
        workspace_id,
        run_id=run["id"],
        node_id="pick",
        drops=[
            (ids[1], "rule_failed", "domain eq a.com"),
            (ids[2], "rule_failed", "domain eq a.com"),
        ],
    )

    inspector = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/nodes/pick/leads", headers=as_user()
    )
    assert inspector.status_code == 200, inspector.text
    dropped = {lead["id"]: lead for lead in inspector.json()["dropped"]}
    assert set(dropped) == {ids[1], ids[2]}
    # The gate's sentence on the lead is not why this step dropped it.
    assert dropped[ids[1]]["drop_reason"] == "rule_failed"
    assert dropped[ids[1]]["drop_label"] == "failed a filter rule"
    assert dropped[ids[1]]["drop_detail"] == "domain eq a.com"

    summary = await client.get(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/dropped", headers=as_user()
    )
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body["run"]["id"] == run["id"]
    assert body["total_dropped"] == 2
    steps = {node["node_id"]: node for node in body["nodes"]}
    assert steps["pick"]["title"] == "Filter"
    assert steps["pick"]["dropped"] == 2
    assert steps["pick"]["leads_in"] == 3 and steps["pick"]["leads_out"] == 1
    [reason] = steps["pick"]["reasons"]
    assert reason["label"] == "failed a filter rule" and reason["count"] == 2
    assert {lead["id"] for lead in reason["examples"]} == {ids[1], ids[2]}
    assert reason["examples"][0]["drop_detail"] == "domain eq a.com"
    # A step that dropped nothing is listed with an empty reason list, not left out.
    assert steps["seed"]["dropped"] == 0 and steps["seed"]["reasons"] == []


@requires_db
async def test_rejecting_leads_in_review_records_the_drop(client) -> None:
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    workspace_id, campaign_id = await setup_campaign(client)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])
    ids = await leads_repo.upsert_many(
        workspace_id,
        campaign_id,
        [{"external_key": f"s{i}.com", "domain": f"s{i}.com"} for i in range(3)],
    )
    await handlers.human_review(
        _ctx({"id": workspace_id}, campaign_id, run["id"], "human_review", {"title": "Pick"}, ids)
    )
    pending = (
        await client.get(
            f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals", headers=as_user()
        )
    ).json()
    await client.post(
        f"/workspaces/{workspace_id}/campaigns/{campaign_id}/approvals/{pending[0]['id']}",
        json={"lead_ids": ids[:1], "approve": True},
        headers=as_user(),
    )

    recorded = await drops.drops_for_node(run["id"], "human_review_1", ids)
    assert set(recorded) == set(ids[1:])
    assert {r["reason"] for r in recorded.values()} == {"not_selected_in_review"}


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        ("valid", "deliverable", "valid"),
        ("webmail", "deliverable", "valid"),
        ("accept_all", "risky", "probable"),
        ("invalid", "undeliverable", "invalid"),
        ("disposable", "", "invalid"),
        ("unknown", "risky", "risky"),
        ("unknown", "unknown", "unverified"),
        ("", "", ""),
    ],
)
def test_tomba_verdicts_map_onto_okoms_vocabulary(status: str, result: str, expected: str) -> None:
    """An accept-all domain is probable, never valid, exactly as the in-house verifier says."""
    from core.providers.contacts import tomba_status

    assert tomba_status(status, result) == expected
