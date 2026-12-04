"""Campaign execution.

One job per node. A node runs, records what it produced, and enqueues its children — so
the DAG walks itself through the queue rather than being held in any process's memory.
That is what lets a campaign survive a deploy, a crash, or a nine-day wait between steps.

Nodes with several parents wait for all of them: `_ready_to_run` checks that every upstream
node run has completed, and the last parent to finish is the one that starts the child.
"""

from __future__ import annotations

from typing import Any

import structlog

from core import db
from core.billing import credits
from core.config import get_settings
from core.errors import (
    BudgetExceeded,
    InsufficientCredits,
    ProviderError,
    UnprofitableCampaign,
    ValidationError,
)
from core.nodes import blueprint as bp
from core.nodes import registry
from core.nodes.context import NodeContext
from core.nodes.handlers import HANDLERS
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import campaigns as campaigns_repo

log = structlog.get_logger(__name__)

START_RUN = "campaign.start"
RUN_NODE = "campaign.node"


@handler(START_RUN)
async def start_campaign(job: Job) -> dict[str, object]:
    """Open a run and enqueue the source nodes."""
    campaign_id = str(job.payload["campaign_id"])
    run_id = str(job.payload["run_id"])

    run = await campaigns_repo.get_run(run_id)
    if run["status"] != "running":
        # Paused or cancelled between the run being created and this job being claimed.
        return {"skipped": f"run is {run['status']}"}

    blueprint_row = await campaigns_repo.get_blueprint(run["blueprint_id"])
    graph = bp.validate(blueprint_row["graph"])

    roots = graph.roots()
    log.info("campaign.start", campaign_id=campaign_id, run_id=run_id, roots=len(roots))

    for node in roots:
        await _enqueue_node(job.workspace_id, campaign_id, run_id, node["id"], [])

    return {"roots": [n["id"] for n in roots]}


@handler(RUN_NODE)
async def run_node(job: Job) -> dict[str, object]:
    """Execute one node, then start whichever children are now ready."""
    payload = job.payload
    campaign_id = str(payload["campaign_id"])
    run_id = str(payload["run_id"])
    node_id = str(payload["node_id"])
    inbound: list[str] = list(payload.get("lead_ids") or [])

    run = await campaigns_repo.get_run(run_id)
    if run["status"] != "running":
        # The user paused or cancelled while this job sat in the queue.
        return {"skipped": f"run is {run['status']}"}

    try:
        await budget_guard(campaign_id)
    except (BudgetExceeded, UnprofitableCampaign) as exc:
        # Not a failure: each guard did exactly what it was asked to. Pausing (rather
        # than failing) reuses the existing Resume flow -- raising the cap, or fixing a
        # graph that finds nobody, then hitting Resume replays this node.
        await campaigns_repo.pause_run(run_id, error=str(exc))
        log.info(
            "campaign.budget_exceeded", campaign_id=campaign_id, run_id=run_id, node_id=node_id
        )
        return {"paused": True, "reason": str(exc)}

    kind_name = ""
    lead_ids = inbound
    try:
        blueprint_row = await campaigns_repo.get_blueprint(run["blueprint_id"])
        graph = bp.validate(blueprint_row["graph"])
        node = graph.by_id().get(node_id)
        if node is None:
            raise ValidationError(f"Node {node_id!r} is not in this run's blueprint.")

        kind_name = str(node["kind"])
        kind = registry.get(kind_name)
        fn = HANDLERS.get(kind_name)
        if kind is None or fn is None:
            raise ValidationError(f"No handler for node kind {kind_name!r}.")

        # Merge everything upstream produced, so a node with two parents sees both sets.
        lead_ids = await _collect_inputs(run_id, node, inbound)
        await _mark_node(
            run_id,
            campaign_id,
            job.workspace_id,
            node_id,
            kind_name,
            "running",
            leads_in=len(lead_ids),
        )

        ctx = NodeContext(
            workspace_id=job.workspace_id or "",
            campaign_id=campaign_id,
            run_id=run_id,
            node_id=node_id,
            kind=kind_name,
            config=node.get("config") or {},
            input_lead_ids=lead_ids,
        )
        result = await fn(ctx)
    except (BudgetExceeded, UnprofitableCampaign) as exc:
        # Refill-capable nodes check the cap between provider calls as well as on entry.
        await _mark_node(
            run_id,
            campaign_id,
            job.workspace_id,
            node_id,
            kind_name,
            "pending",
            leads_in=len(lead_ids),
            error=str(exc),
        )
        await campaigns_repo.pause_run(run_id, error=str(exc))
        return {"paused": True, "reason": str(exc)}
    except InsufficientCredits as exc:
        # Out of credits is a pause, like a budget cap: nothing about the campaign is
        # wrong, the workspace just cannot pay for the next result yet. The node goes
        # back to pending so Resume replays it after a top-up; the contacts it already
        # found stay found and stay charged, because `charge_result` is idempotent.
        await _mark_node(
            run_id,
            campaign_id,
            job.workspace_id,
            node_id,
            kind_name,
            "pending",
            leads_in=len(lead_ids),
            error=str(exc),
        )
        await campaigns_repo.pause_run(
            run_id,
            error="Out of credits. Add credits to the workspace and resume the campaign.",
        )
        log.info("campaign.out_of_credits", campaign_id=campaign_id, run_id=run_id, node_id=node_id)
        return {"paused": True, "reason": str(exc)}
    except (ProviderError, ValidationError) as exc:
        retrying = exc.retryable and job.attempts < job.max_attempts
        await _mark_node(
            run_id,
            campaign_id,
            job.workspace_id,
            node_id,
            kind_name,
            "pending" if retrying else "failed",
            leads_in=len(lead_ids),
            error=str(exc),
        )
        if not retrying:
            await campaigns_repo.finish_run(run_id, "failed", str(exc))
        raise

    if result.waiting:
        # human_review: the branch stops here until the approval is resolved.
        await _mark_node(
            run_id,
            campaign_id,
            job.workspace_id,
            node_id,
            kind_name,
            "waiting",
            leads_in=len(lead_ids),
            stats=result.stats,
        )
        return {"waiting": True, **result.stats}

    await _mark_node(
        run_id,
        campaign_id,
        job.workspace_id,
        node_id,
        kind_name,
        "completed",
        leads_in=len(lead_ids),
        leads_out=len(result.lead_ids),
        # `emitted` is how a node with several parents reassembles their outputs: the child
        # reads it back from each parent's node_run rather than relying on job payloads,
        # which only ever carry one parent's set.
        stats={**result.stats, "emitted": result.lead_ids},
    )

    await advance_from(job.workspace_id or "", campaign_id, run_id, node_id, result.lead_ids)

    return {"leads_out": len(result.lead_ids), **result.stats}


async def advance_from(
    workspace_id: str, campaign_id: str, run_id: str, node_id: str, lead_ids: list[str]
) -> None:
    """Start the children of a finished node, and close the run if nothing is left.

    Also called by the approvals endpoint when a human_review is resolved, which is how a
    paused branch resumes with the subset the user kept.
    """
    run = await campaigns_repo.get_run(run_id)
    blueprint_row = await campaigns_repo.get_blueprint(run["blueprint_id"])
    graph = bp.validate(blueprint_row["graph"])

    children = graph.children_of(node_id)

    for child in children:
        if await _ready_to_run(run_id, child):
            await _enqueue_node(workspace_id, campaign_id, run_id, child["id"], lead_ids)

    if not children:
        await finish_if_done(run_id, graph)


async def _enqueue_node(
    workspace_id: str | None, campaign_id: str, run_id: str, node_id: str, lead_ids: list[str]
) -> None:
    await queue.enqueue(
        RUN_NODE,
        {
            "campaign_id": campaign_id,
            "run_id": run_id,
            "node_id": node_id,
            "lead_ids": lead_ids,
        },
        workspace_id=workspace_id,
        # One run of a node per run of a campaign. Without this, a node with two parents
        # would be enqueued twice and process its leads twice.
        dedupe_key=f"node:{run_id}:{node_id}",
    )


async def _collect_inputs(run_id: str, node: dict, inbound: list[str]) -> list[str]:
    """Union the lead ids produced by every parent of this node."""
    parents = node.get("inputs") or []
    if len(parents) <= 1:
        return inbound

    rows = await db.fetch(
        "SELECT stats FROM node_runs WHERE run_id = $1 AND node_id = ANY($2::text[])",
        run_id,
        parents,
    )
    merged: list[str] = list(inbound)
    seen = set(merged)
    for row in rows:
        for lead_id in (row["stats"] or {}).get("emitted", []):
            if lead_id not in seen:
                seen.add(lead_id)
                merged.append(lead_id)
    return merged


async def _ready_to_run(run_id: str, child: dict) -> bool:
    """True when every parent of this node has finished."""
    parents = child.get("inputs") or []
    if len(parents) <= 1:
        return True

    done = await db.fetchval(
        "SELECT count(*) FROM node_runs WHERE run_id = $1 AND node_id = ANY($2::text[])"
        " AND status = 'completed'",
        run_id,
        parents,
    )
    return int(done or 0) >= len(parents)


async def finish_if_done(run_id: str, graph: bp.Blueprint) -> None:
    """Close the run once no node is still running, pending or waiting on a human.

    Re-checks the run's own status first: a node can finish after the campaign was paused
    mid-execution (the job's claim-time check ran before the long-lived handler call), and
    reporting "completed" over a status the user just set to "paused" would silently undo
    the pause. Resuming later re-walks the graph and calls this again, so a run left
    fully settled-but-paused here still closes out once resumed.
    """
    run = await campaigns_repo.get_run(run_id)
    if run["status"] != "running":
        return

    rows = await db.fetch("SELECT node_id, status FROM node_runs WHERE run_id = $1", run_id)
    statuses = {r["node_id"]: r["status"] for r in rows}

    if any(status in {"running", "pending", "waiting"} for status in statuses.values()):
        return

    # A node with no record yet is still expected to run; the run is not over.
    if any(node["id"] not in statuses for node in graph.nodes):
        return

    await campaigns_repo.finish_run(run_id, "completed")
    log.info("campaign.run_complete", run_id=run_id)


async def _mark_node(
    run_id: str,
    campaign_id: str,
    workspace_id: str | None,
    node_id: str,
    kind: str,
    status: str,
    *,
    leads_in: int = 0,
    leads_out: int = 0,
    stats: dict | None = None,
    error: str = "",
) -> None:
    payload = dict(stats or {})
    spent = await _node_spend(campaign_id, node_id)

    await db.execute(
        """
        INSERT INTO node_runs
            (workspace_id, run_id, campaign_id, node_id, kind, status, leads_in, leads_out,
             credits_spent, stats, error, started_at, finished_at)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,
                CASE WHEN $6 = 'running' THEN now() ELSE NULL END,
                CASE WHEN $6 IN ('completed','failed','skipped') THEN now() ELSE NULL END)
        ON CONFLICT (run_id, node_id) DO UPDATE SET
            status        = EXCLUDED.status,
            leads_in      = GREATEST(node_runs.leads_in, EXCLUDED.leads_in),
            leads_out     = GREATEST(node_runs.leads_out, EXCLUDED.leads_out),
            credits_spent = EXCLUDED.credits_spent,
            stats         = node_runs.stats || EXCLUDED.stats,
            error         = EXCLUDED.error,
            started_at    = coalesce(node_runs.started_at, EXCLUDED.started_at),
            finished_at   = EXCLUDED.finished_at
        """,
        workspace_id,
        run_id,
        campaign_id,
        node_id,
        kind,
        status,
        leads_in,
        leads_out,
        spent,
        payload,
        error[:2000],
    )


async def _node_spend(campaign_id: str, node_id: str) -> int:
    """Actual credits this node has consumed, from the usage log rather than the estimate."""
    value = await db.fetchval(
        "SELECT coalesce(sum(credits), 0) FROM usage_events"
        " WHERE campaign_id = $1 AND node_id = $2",
        campaign_id,
        node_id,
    )
    return int(value or 0)


async def budget_guard(campaign_id: str) -> None:
    """Refuse to start more work once a campaign has reached its own spending cap.

    Two ceilings, for two different failures. `budget_credits` is the per-campaign limit the
    user set in the UI, measured against what they have been charged, so one campaign cannot
    run away with a balance other campaigns are also drawing from. `_cost_guard` is ours: it
    stops a campaign consuming vendor calls without delivering results, which the workspace
    balance used to do implicitly and no longer does now that vendor work is not billed.

    Checked once per node, before the node runs -- not before every metered provider call
    inside it. A call's own cost (LLM output tokens, in particular) is only known after it
    completes, so no check placed before an individual call could be exact either way; the
    node is the smallest unit of work this guard can cleanly stop ahead of. That means a
    single node can still push spend past the cap by its own cost -- the same trade-off
    `ensure_affordable` already accepts for the workspace floor, just at node instead of
    campaign-run granularity.
    """
    campaign = await campaigns_repo.get(campaign_id)
    earned = int(campaign.get("spent_credits") or 0)

    cap = int(campaign.get("budget_credits") or 0)
    if cap > 0 and earned >= cap:
        raise BudgetExceeded(campaign_id=campaign_id, cap=cap, spent=earned)

    _cost_guard(campaign_id, campaign, earned)


def _cost_guard(campaign_id: str, campaign: dict[str, Any], earned: int) -> None:
    """Stop a campaign whose vendor cost has run away from what it delivered.

    Vendor calls no longer debit the customer, so the workspace balance no longer stops a
    graph that searches forever and finds nobody. Without this, the cost of a broken
    campaign is unbounded and lands entirely on us.

    Two terms, because one is not enough. A campaign has to be allowed to spend *something*
    before its first contact -- discovery and research come before any result exists -- so
    there is a flat grace amount. After that the ceiling is proportional to what the
    campaign has actually earned, which is the part that scales with a large legitimate run.
    """
    settings = get_settings()
    grace = int(settings.campaign_cost_grace_credits)
    multiple = float(settings.campaign_cost_ceiling_multiple)
    if grace <= 0 and multiple <= 0:
        return

    cost = int(campaign.get("cost_credits") or 0)
    ceiling = max(grace, int(earned * multiple))
    if cost > ceiling:
        raise UnprofitableCampaign(
            campaign_id=campaign_id, cost=cost, earned=earned, ceiling=ceiling
        )


__all__ = ["START_RUN", "RUN_NODE", "advance_from", "budget_guard", "credits", "finish_if_done"]
