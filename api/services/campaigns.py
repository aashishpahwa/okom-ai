"""Campaign use cases: design, run, inspect, review."""

from __future__ import annotations

from typing import Any

from core import db
from core.agents.architect import Progress, run_architect
from core.agents.email_writer import Brand
from core.billing import credits, pricing
from core.errors import Conflict, NotFound, ValidationError
from core.nodes import blueprint as bp
from core.nodes import drops, registry
from core.providers.base import UsageContext
from core.providers.llm import display_model
from core.queue import queue
from core.repositories import analytics as analytics_repo
from core.repositories import brands as brands_repo
from core.repositories import campaigns as campaigns_repo
from core.repositories import leads as leads_repo
from core.repositories import sequences as sequences_repo
from worker.handlers.campaign import RUN_NODE, START_RUN, advance_from, finish_if_done

# ─── Lookups ─────────────────────────────────────────────────────────────────


async def owned(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    """The campaign, or a 404 that does not reveal whether it exists elsewhere."""
    try:
        campaign = await campaigns_repo.get(campaign_id)
    except NotFound:
        raise NotFound(f"Campaign {campaign_id} not found in this workspace") from None
    if campaign["workspace_id"] != workspace_id:
        raise NotFound(f"Campaign {campaign_id} not found in this workspace")
    return campaign


def budget_state(campaign: dict[str, Any]) -> dict[str, Any]:
    """cap == 0 means uncapped, matching budget_guard's own no-op-at-zero convention."""
    cap = int(campaign.get("budget_credits") or 0)
    spent = int(campaign.get("spent_credits") or 0)
    return {
        "cap": cap,
        "spent": spent,
        "remaining": max(cap - spent, 0) if cap > 0 else None,
        "exceeded": cap > 0 and spent >= cap,
    }


async def detail(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    campaign = await owned(campaign_id, workspace_id)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    run = await campaigns_repo.latest_run(campaign_id)
    run_blueprint = await campaigns_repo.get_blueprint(run["blueprint_id"]) if run else None
    return {
        "campaign": campaign,
        "blueprint": blueprint,
        # Kept separate from the active design: a design may be revised after a run starts,
        # but its execution state always belongs to the immutable blueprint it pinned.
        "run_blueprint": run_blueprint,
        "run": run,
        "node_runs": await campaigns_repo.node_runs(run["id"]) if run else [],
        "lead_schema": await campaigns_repo.lead_schema(campaign_id),
        "lead_count": await leads_repo.count_for_campaign(campaign_id),
        "budget": budget_state(campaign),
        # People each sequence step is holding for a yes. A finished run with anyone here
        # is not finished for the person reading it: the canvas and the page say so.
        "awaiting_send": await sequences_repo.held_by_node(campaign_id),
    }


# ─── The architect ───────────────────────────────────────────────────────────


async def chat_history(campaign_id: str, workspace_id: str) -> list[dict[str, Any]]:
    await owned(campaign_id, workspace_id)
    rows = await db.fetch(
        """
        SELECT m.role, m.content, m.created_at, m.blueprint_id
        FROM agent_messages m
        JOIN agent_threads t ON t.id = m.thread_id
        WHERE t.campaign_id = $1 AND m.role IN ('user', 'assistant')
        ORDER BY m.created_at
        """,
        campaign_id,
    )
    return [
        {
            "role": r["role"],
            "content": r["content"],
            "created_at": r["created_at"],
            "blueprint_id": str(r["blueprint_id"]) if r["blueprint_id"] else None,
        }
        for r in rows
    ]


async def _ensure_thread(workspace_id: str, campaign_id: str, user_id: str) -> str:
    existing = await db.fetchval(
        "SELECT id FROM agent_threads WHERE campaign_id = $1 AND agent = 'architect' LIMIT 1",
        campaign_id,
    )
    if existing:
        return str(existing)
    created = await db.fetchval(
        "INSERT INTO agent_threads (workspace_id, campaign_id, agent, created_by)"
        " VALUES ($1, $2, 'architect', $3) RETURNING id",
        workspace_id,
        campaign_id,
        user_id,
    )
    return str(created)


async def _history(thread_id: str) -> list[dict[str, Any]]:
    """Prior turns in Messages-API shape.

    Only user and assistant text is replayed. Tool calls are not: the agent re-reads the
    registry each turn anyway, and replaying stale tool results would let it act on a node
    vocabulary that has since changed.
    """
    rows = await db.fetch(
        "SELECT role, content FROM agent_messages WHERE thread_id = $1"
        " AND role IN ('user', 'assistant') ORDER BY created_at",
        thread_id,
    )
    return [{"role": r["role"], "content": r["content"]} for r in rows if r["content"]]


async def plan(
    campaign_id: str,
    workspace_id: str,
    user_id: str,
    *,
    message: str,
    expected_leads: int = 50,
    on_progress: Progress | None = None,
) -> dict[str, Any]:
    """Talk to the architect. May return a blueprint, questions, or just a reply.

    `on_progress` hears what the architect is doing while it works. It is called only
    after the ownership and credit checks pass, which is what lets the chat endpoint answer
    a refusal as an ordinary HTTP error rather than a streamed one.
    """
    campaign = await owned(campaign_id, workspace_id)

    # The agent's own work costs credits, so refuse before spending rather than after.
    await credits.ensure_affordable(workspace_id, 30)

    thread_id = await _ensure_thread(workspace_id, campaign_id, user_id)
    history = await _history(thread_id)
    history.append({"role": "user", "content": message})

    await db.execute(
        "INSERT INTO agent_messages (thread_id, workspace_id, role, content)"
        " VALUES ($1, $2, 'user', $3)",
        thread_id,
        workspace_id,
        message,
    )

    brand_row = await brands_repo.resolve_for_campaign(campaign_id)
    result = await run_architect(
        UsageContext(workspace_id=workspace_id, campaign_id=campaign_id, node_id="architect"),
        history=history,
        brand=Brand.from_row(brand_row),
        expected_leads=expected_leads,
        on_progress=on_progress,
    )

    blueprint = None
    if result.graph:
        blueprint = await campaigns_repo.save_blueprint(
            campaign_id,
            result.graph,
            authored_by="agent",
            note=result.graph.get("notes", ""),
            estimated_credits=(result.estimate or {}).get("total_credits", 0),
            created_by=user_id,
        )
        if result.campaign_name and campaign["name"] in {"", "Untitled campaign"}:
            await campaigns_repo.update(campaign_id, name=result.campaign_name)

    await db.execute(
        """
        INSERT INTO agent_messages
            (thread_id, workspace_id, role, content, blueprint_id, credits_spent)
        VALUES ($1, $2, 'assistant', $3, $4, $5)
        """,
        thread_id,
        workspace_id,
        result.reply,
        blueprint["id"] if blueprint else None,
        result.credits,
    )

    return {
        "reply": result.reply,
        "blueprint": blueprint,
        "graph": result.graph,
        "estimate": result.estimate,
        "questions": result.questions,
        "credits_spent": result.credits,
    }


async def save_blueprint(
    campaign_id: str,
    workspace_id: str,
    user_id: str,
    *,
    graph: dict[str, Any],
    note: str = "",
) -> dict[str, Any]:
    """Save a user-authored graph as a new version. The repository validates it."""
    await owned(campaign_id, workspace_id)
    # What the customer would be charged for it, not what it costs us to run.
    estimate = registry.estimate_charge(graph)
    return await campaigns_repo.save_blueprint(
        campaign_id,
        graph,
        authored_by="user",
        note=note,
        estimated_credits=estimate.total_credits,
        created_by=user_id,
    )


async def estimate(campaign_id: str, workspace_id: str, *, expected_leads: int) -> dict[str, Any]:
    await owned(campaign_id, workspace_id)
    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    if blueprint is None:
        raise NotFound("This campaign has no blueprint yet.")

    # Two different questions. `charge` is what the user will pay and the only one their
    # balance is measured against; `cost` is what the run consumes in vendor calls, carried
    # for the operator view rather than shown as a price.
    charge = registry.estimate_charge(blueprint["graph"], expected_leads)
    cost = registry.estimate_cost(blueprint["graph"], expected_leads)
    balance = await credits.balance(workspace_id)
    price = pricing.result_price(pricing.CONTACT_FOUND)
    return {
        "total_credits": charge.total_credits,
        "per_node": charge.per_node,
        "assumed_leads": charge.assumed_leads,
        "cost_credits": cost.total_credits,
        "balance": balance,
        # The estimate is a ceiling (every lead yields a contact), and a run pauses when
        # the balance runs out rather than losing anything, so the only thing that has
        # to be true before starting is that the first result can be paid for.
        "affordable": balance >= _starting_charge(charge.total_credits),
        "result_price": price,
        "covers_results": balance // price if price > 0 else None,
    }


def _starting_charge(projected: int) -> int:
    """What a run must be able to pay for before it starts: one result, if it bills any.

    A graph that delivers no billable result costs the customer nothing and needs no
    balance at all; one that does needs enough for its first contact and no more, since it
    pauses (worker/handlers/campaign.py) rather than fails when the balance runs out.
    """
    return min(projected, pricing.result_price(pricing.CONTACT_FOUND))


# ─── Running ─────────────────────────────────────────────────────────────────


async def run(campaign_id: str, workspace_id: str, *, expected_leads: int = 50) -> dict[str, Any]:
    """Start the campaign, refusing if the workspace cannot afford the projection."""
    await owned(campaign_id, workspace_id)

    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    if blueprint is None:
        raise ValidationError("Design the campaign before running it.")

    bp.validate(blueprint["graph"])
    projection = registry.estimate_charge(blueprint["graph"], expected_leads)

    # The projection assumes every lead becomes a contact, which real campaigns never
    # reach, and refusing on it kept a new workspace from running anything larger than
    # its grant. A run that outgrows the balance pauses at the node that could not be
    # paid for and resumes after a top-up (worker/handlers/campaign.py), so all that has
    # to hold at the start is that the first result can be paid for.
    await credits.ensure_affordable(workspace_id, _starting_charge(projection.total_credits))

    started = await campaigns_repo.start_run(campaign_id, workspace_id, blueprint["id"])
    await queue.enqueue(
        START_RUN,
        {"campaign_id": campaign_id, "run_id": started["id"]},
        workspace_id=workspace_id,
        priority=5,
    )
    return {"run": started, "estimated_credits": projection.total_credits}


async def pause(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    campaign = await owned(campaign_id, workspace_id)
    # Only a run can be paused. Pausing a draft used to "work": the status flipped to
    # paused, resume then refused because nothing had run, and the campaign was stuck
    # with a blueprint it could no longer start.
    if campaign["status"] != "running":
        raise Conflict("Only a running campaign can be paused.")
    current = await campaigns_repo.latest_run(campaign_id)
    if current and current["status"] == "running":
        await db.execute("UPDATE campaign_runs SET status = 'paused' WHERE id = $1", current["id"])
    return await campaigns_repo.update(campaign_id, status="paused")


async def resume(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    """Undo a pause.

    Pause existed with no way back, which meant the button was a trap: the only recovery
    was to start a new run and pay for the discovery work twice. Resuming re-queues the
    frontier of the paused run instead.
    """
    campaign = await owned(campaign_id, workspace_id)
    if campaign["status"] not in {"paused", "failed"}:
        raise Conflict("Only a paused or failed campaign can be resumed.")

    current = await campaigns_repo.latest_run(campaign_id)
    if current is None:
        raise Conflict("This campaign has not run yet. Start it instead.")

    blueprint = await campaigns_repo.get_blueprint(current["blueprint_id"])
    graph = bp.validate(blueprint["graph"])
    states = {r["node_id"]: r for r in await campaigns_repo.node_runs(current["id"])}

    # Re-enqueue only the frontier: nodes that never finished, whose parents all did.
    # Walking the graph rather than replaying every completed node is what keeps resume
    # from re-running -- and re-charging for -- work the campaign already paid for. A node
    # sitting at `waiting` is parked on a human decision and is left alone; resolving its
    # approval is what moves it.
    settled = {"completed", "skipped", "waiting"}
    done = {node_id for node_id, r in states.items() if r["status"] == "completed"}
    restarted: list[str] = []

    for node in graph.nodes:
        node_id = node["id"]
        if (states.get(node_id) or {}).get("status") in settled:
            continue
        parents = node.get("inputs") or []
        if not all(parent in done for parent in parents):
            continue

        inbound: list[str] = []
        seen: set[str] = set()
        for parent in parents:
            for lead_id in ((states.get(parent) or {}).get("stats") or {}).get("emitted", []):
                if lead_id not in seen:
                    seen.add(lead_id)
                    inbound.append(lead_id)

        await queue.enqueue(
            RUN_NODE,
            {
                "campaign_id": campaign_id,
                "run_id": str(current["id"]),
                "node_id": node_id,
                "lead_ids": inbound,
            },
            workspace_id=workspace_id,
            priority=5,
            dedupe_key=f"node:{current['id']}:{node_id}",
        )
        restarted.append(node_id)

    await db.execute("UPDATE campaign_runs SET status = 'running' WHERE id = $1", current["id"])
    await campaigns_repo.update(campaign_id, status="running")

    # Nothing left to restart can mean everything already finished while the run was
    # paused -- finish_if_done's own completion check was skipped in that window because
    # the run was not "running" yet. Re-check now that it is, so the run does not sit
    # "running" forever with no queued job left to ever close it out.
    if not restarted:
        await finish_if_done(str(current["id"]), graph)

    updated = await campaigns_repo.get(campaign_id)
    refreshed_run = await campaigns_repo.get_run(str(current["id"]))
    return {"campaign": updated, "run": refreshed_run, "restarted": restarted}


async def update(campaign_id: str, workspace_id: str, **fields: Any) -> dict[str, Any]:
    """Rename a campaign, or cap what it may spend."""
    await owned(campaign_id, workspace_id)
    updates = {k: v for k, v in fields.items() if v is not None}
    if not updates:
        raise ValidationError("Nothing to update.")
    return await campaigns_repo.update(campaign_id, **updates)


async def delete(campaign_id: str, workspace_id: str) -> None:
    """Delete a campaign and everything under it.

    Refused while it is running: deleting a campaign mid-send would leave the worker
    holding rows that no longer exist, and there is a pause button for that.
    """
    campaign = await owned(campaign_id, workspace_id)
    if campaign["status"] == "running":
        raise Conflict("Pause the campaign before deleting it.")
    # Runs point at blueprints with ON DELETE RESTRICT, and the blueprint cascade fires
    # before the run cascade, so a campaign that has ever run could not be deleted at
    # all: the RESTRICT check saw its runs still standing and the request died with a
    # foreign-key error. Clear the runs first, in the same transaction.
    async with db.transaction() as conn:
        await conn.execute("DELETE FROM campaign_runs WHERE campaign_id = $1", campaign_id)
        await conn.execute("DELETE FROM campaigns WHERE id = $1", campaign_id)


# ─── Leads ───────────────────────────────────────────────────────────────────


async def leads_page(
    campaign_id: str,
    workspace_id: str,
    *,
    stage: str | None = None,
    query: str = "",
    sort: str = "created_at",
    order: str = "asc",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """One page of the lead table, with its filter applied server side."""
    await owned(campaign_id, workspace_id)
    page = await leads_repo.search_for_campaign(
        campaign_id, stage=stage, query=query, sort=sort, order=order, limit=limit, offset=offset
    )
    page["leads"] = await leads_repo.with_enrollments(campaign_id, page["leads"])
    return {
        "schema": await campaigns_repo.lead_schema(campaign_id),
        "leads": page["leads"],
        "filtered": page["filtered"],
        "total": await leads_repo.count_for_campaign(campaign_id),
        "stage_counts": await campaigns_repo.stage_counts(campaign_id),
        "limit": limit,
        "offset": offset,
    }


async def lead_detail(campaign_id: str, workspace_id: str, lead_id: str) -> dict[str, Any]:
    """One lead, with the full story of what the campaign did to it."""
    await owned(campaign_id, workspace_id)
    lead = await leads_repo.get_one(campaign_id, lead_id)
    if lead is None:
        raise NotFound("Lead not found in this campaign.")
    lead = (await leads_repo.with_enrollments(campaign_id, [lead]))[0]
    return {
        "lead": lead,
        "schema": await campaigns_repo.lead_schema(campaign_id),
        "timeline": await analytics_repo.lead_timeline(lead_id),
    }


async def node_leads(
    campaign_id: str, workspace_id: str, node_id: str, *, limit: int = 200
) -> dict[str, Any]:
    """What went into a node, what came out, and what it dropped.

    A node run records the ids it emitted in `stats.emitted`, so "out" is read directly and
    "in" is the union of what its upstream nodes emitted -- which the blueprint names in
    each node's `inputs`. Dropped is the difference. That makes a filter auditable: the
    counts on the canvas say 71 in / 64 out, and this says which 7 and why.
    """
    await owned(campaign_id, workspace_id)

    current = await campaigns_repo.latest_run(campaign_id)
    if not current:
        raise NotFound("This campaign has not run yet.")

    runs = {r["node_id"]: r for r in await campaigns_repo.node_runs(current["id"])}
    node_run = runs.get(node_id)
    if node_run is None:
        raise NotFound(f"Node {node_id!r} has not run yet.")

    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    graph = blueprint["graph"] if blueprint else {"nodes": []}
    node: dict[str, Any] = next((n for n in graph.get("nodes", []) if n.get("id") == node_id), {})

    def emitted(nid: str) -> list[str]:
        stats = (runs.get(nid) or {}).get("stats") or {}
        return list(stats.get("emitted") or [])

    out_ids = emitted(node_id)

    in_ids: list[str] = []
    for upstream in node.get("inputs") or []:
        for lead_id in emitted(upstream):
            if lead_id not in in_ids:
                in_ids.append(lead_id)

    out_set = set(out_ids)
    dropped_ids = [lead_id for lead_id in in_ids if lead_id not in out_set]

    # A node that is still running has not written stats.emitted yet, so in/out/dropped are
    # all empty and the panel would sit blank for the minutes the node takes. Enrichment
    # writes each lead the moment it finishes it, though, so progress is readable from the
    # leads themselves: a lead counts as done once the node's declared fields are present.
    progress: dict[str, Any] = {}
    if node_run["status"] == "running":
        field_keys = [
            str(f.get("key"))
            for f in (node.get("config") or {}).get("fields") or []
            if f.get("key")
        ]
        pending_ids = list(in_ids)
        done_ids: list[str] = []
        if field_keys:
            in_flight = await leads_repo.get_many(in_ids)
            done_ids = [
                lead["id"]
                for lead in in_flight
                if any((lead.get("data") or {}).get(k) for k in field_keys)
            ]
            done_set = set(done_ids)
            pending_ids = [lead_id for lead_id in in_ids if lead_id not in done_set]

        progress = {
            "done": len(done_ids),
            "total": len(in_ids),
            "fields": field_keys,
            # Newest first: the tail of this list is what the worker is chewing through now.
            "done_leads": await leads_repo.get_many(done_ids[-12:][::-1]),
            "pending": len(pending_ids),
        }

    # Each dropped lead carries the reason the node recorded for it, in words. The node
    # wrote it at the moment it decided, so the panel does not have to guess from
    # whichever field happens to be on the lead.
    dropped = await leads_repo.get_many(dropped_ids[:limit])
    reasons = await drops.drops_for_node(current["id"], node_id, [lead["id"] for lead in dropped])
    for lead in dropped:
        why = reasons.get(lead["id"])
        lead["drop_reason"] = why["reason"] if why else ""
        lead["drop_detail"] = why["detail"] if why else ""
        lead["drop_label"] = why["label"] if why else ""

    return {
        "node_id": node_id,
        "kind": node_run["kind"],
        "status": node_run["status"],
        "leads_in": node_run["leads_in"],
        "leads_out": node_run["leads_out"],
        "credits_spent": node_run["credits_spent"],
        "stats": {k: v for k, v in (node_run["stats"] or {}).items() if k != "emitted"},
        "error": node_run["error"],
        "schema": await campaigns_repo.lead_schema(campaign_id),
        "inputs": node.get("inputs") or [],
        "in": await leads_repo.get_many(in_ids[:limit]),
        "out": await leads_repo.get_many(out_ids[:limit]),
        "dropped": dropped,
        "progress": progress,
    }


# How many leads a reason lists by name before it is just a count.
DROP_EXAMPLES = 3


async def dropped_summary(campaign_id: str, workspace_id: str) -> dict[str, Any]:
    """Everything the latest run let go, step by step, with the reasons and their counts.

    The canvas edge says "87 in, 24 out" and the inspector, one node at a time, says which.
    This is the whole run's answer on one screen: each step in reading order, how many it
    dropped, why, and a few by name, so a person can tell a filter that is doing its job
    from one that is throwing the campaign away. Read from the `dropped` events the nodes
    write as they decide, so it is live while the run is.
    """
    await owned(campaign_id, workspace_id)
    run = await campaigns_repo.latest_run(campaign_id)
    if not run:
        return {"run": None, "nodes": [], "total_dropped": 0}

    node_rows = {r["node_id"]: r for r in await campaigns_repo.node_runs(run["id"])}
    blueprint = await campaigns_repo.get_blueprint(run["blueprint_id"])
    graph_nodes = list((blueprint["graph"] if blueprint else {}).get("nodes") or [])

    rows = await drops.drops_for_run(campaign_id, run["id"])
    by_node: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_node.setdefault(row["node_id"], []).append(row)

    example_ids: list[str] = []
    for node_drops in by_node.values():
        per_reason: dict[str, int] = {}
        for row in node_drops:
            if per_reason.get(row["reason"], 0) < DROP_EXAMPLES:
                example_ids.append(row["lead_id"])
                per_reason[row["reason"]] = per_reason.get(row["reason"], 0) + 1
    examples = {lead["id"]: lead for lead in await leads_repo.get_many(example_ids)}

    nodes: list[dict[str, Any]] = []
    ordered = [n["id"] for n in graph_nodes if n.get("id") in node_rows]
    ordered += [nid for nid in node_rows if nid not in ordered]
    for node_id in ordered:
        node_run = node_rows[node_id]
        node_drops = by_node.get(node_id) or []
        if not node_drops and node_run["status"] not in ("running", "completed"):
            continue
        grouped: dict[str, dict[str, Any]] = {}
        for row in node_drops:
            bucket = grouped.setdefault(
                row["reason"],
                {
                    "reason": row["reason"],
                    "label": drops.describe_drop(row["reason"]),
                    "count": 0,
                    "examples": [],
                },
            )
            bucket["count"] += 1
            lead = examples.get(row["lead_id"])
            if lead is not None and len(bucket["examples"]) < DROP_EXAMPLES:
                bucket["examples"].append({**lead, "drop_detail": row["detail"]})
        nodes.append(
            {
                "node_id": node_id,
                "kind": node_run["kind"],
                "title": _title_for(node_run["kind"]),
                "status": node_run["status"],
                "leads_in": node_run["leads_in"],
                "leads_out": node_run["leads_out"],
                "dropped": len(node_drops),
                "reasons": sorted(grouped.values(), key=lambda r: (-r["count"], r["label"])),
            }
        )

    return {
        "run": {"id": run["id"], "status": run["status"]},
        "nodes": nodes,
        "total_dropped": len(rows),
    }


# ─── The run, narrated ───────────────────────────────────────────────────────

# A model call is metered as two rows (input and output tokens) written back to back; the
# log shows them as one call. The window is generous because the two writes are separate
# transactions on a remote database.
_TOKEN_OPERATIONS = {"input_tokens", "output_tokens"}
_FOLD_WINDOW_SECONDS = 3.0


def describe_call(
    provider: str, operation: str, units: float, metadata: dict[str, Any]
) -> tuple[str, str]:
    """One metered provider call, in words: what the agent did, and to what.

    The wording lives here, once, so the web app, the MCP tools and anything else that
    shows the run log agree on what a row means. A provider that starts recording a new
    operation shows up as "provider operation" until it gets a line here, never as a
    blank row.
    """
    query = str(metadata.get("query") or "").strip()
    url = str(metadata.get("url") or "").strip()
    domain = str(metadata.get("domain") or "").strip()
    model = str(metadata.get("model") or "").strip()
    count = int(metadata.get("count") or units or 0)
    plural = "s" if count != 1 else ""

    if operation in _TOKEN_OPERATIONS:
        return f"Reasoned with {display_model(model) or 'the model'}", ""
    if operation == "search":
        if query:
            return "Searched the web", query
        if domain:
            return "Looked for people at", domain
        return "Searched the web", ""
    if operation == "fetch":
        return "Read a page", _short_url(url)
    if operation == "extract":
        return "Pulled the text of pages", f"{count} page{plural}"
    if operation == "webset":
        return "Built a web set", query
    if operation == "verify":
        return "Verified an email address", ""
    if operation == "find":
        return "Looked for an email at", domain
    if operation == "enrich":
        return "Enriched contacts", f"{count} contact{plural}"
    return f"{provider} {operation}".strip(), ""


def _short_url(url: str, limit: int = 72) -> str:
    bare = url.split("://", 1)[-1].rstrip("/")
    return bare if len(bare) <= limit else bare[: limit - 1] + "…"


def _node_event(row: dict[str, Any], title: str, at: Any, status: str) -> dict[str, Any]:
    leads_in = int(row.get("leads_in") or 0)
    leads_out = int(row.get("leads_out") or 0)
    if status == "running":
        detail = f"{leads_in} lead{'s' if leads_in != 1 else ''} in" if leads_in else ""
    elif status == "completed":
        detail = f"{leads_out} of {leads_in} kept" if leads_in else f"{leads_out} found"
    elif status == "waiting":
        detail = "stopped until you look"
    elif status == "failed":
        detail = str(row.get("error") or "")[:200]
    else:
        detail = ""
    return {
        "id": f"node:{row['node_id']}:{status}",
        "at": at.isoformat(),
        "node_id": row["node_id"],
        "node_title": title,
        "kind": "node",
        "status": status,
        "title": title,
        "detail": detail,
        "credits": int(row.get("credits_spent") or 0) if status != "running" else 0,
        "_at": at,
    }


async def activity(campaign_id: str, workspace_id: str, *, limit: int = 80) -> dict[str, Any]:
    """The latest run as a log, newest first.

    Every provider call the agent made, with what it searched, read or asked and what it
    cost, plus every node starting, finishing, or stopping for a person. Read from the
    usage log the meter already writes, so it costs the worker nothing and cannot
    disagree with the bill.
    """
    await owned(campaign_id, workspace_id)

    run = await campaigns_repo.latest_run(campaign_id)
    if run is None:
        return {"run": None, "items": [], "credits": 0}

    started_at = run["started_at"]
    rows = await db.fetch(
        """
        SELECT id, node_id, provider, operation, units, credits, metadata, created_at
        FROM usage_events
        WHERE campaign_id = $1 AND created_at >= $2
        ORDER BY created_at DESC
        LIMIT $3
        """,
        campaign_id,
        started_at,
        limit,
    )
    spent = await db.fetchval(
        "SELECT coalesce(sum(credits), 0) FROM usage_events"
        " WHERE campaign_id = $1 AND created_at >= $2",
        campaign_id,
        started_at,
    )

    node_rows = await campaigns_repo.node_runs(run["id"])
    titles = {r["node_id"]: _title_for(r["kind"]) for r in node_rows}

    items: list[dict[str, Any]] = []
    for row in rows:
        metadata = row["metadata"] or {}
        title, detail = describe_call(
            row["provider"], row["operation"], float(row["units"] or 0), metadata
        )
        previous = items[-1] if items else None
        if (
            row["operation"] in _TOKEN_OPERATIONS
            and previous is not None
            and previous["kind"] == "call"
            and previous["title"] == title
            and previous["node_id"] == row["node_id"]
            and abs((previous["_at"] - row["created_at"]).total_seconds()) <= _FOLD_WINDOW_SECONDS
        ):
            previous["credits"] += int(row["credits"] or 0)
            continue
        items.append(
            {
                "id": str(row["id"]),
                "at": row["created_at"].isoformat(),
                "node_id": row["node_id"],
                "node_title": titles.get(row["node_id"], row["node_id"]),
                "kind": "call",
                "status": None,
                "title": title,
                "detail": detail,
                "credits": int(row["credits"] or 0),
                "_at": row["created_at"],
            }
        )

    for row in node_rows:
        title = titles[row["node_id"]]
        status = row["status"]
        if row.get("started_at"):
            items.append(_node_event(row, title, row["started_at"], "running"))
        if status in {"completed", "failed", "skipped"} and row.get("finished_at"):
            items.append(_node_event(row, title, row["finished_at"], status))
        elif status == "waiting" and row.get("started_at"):
            items.append(_node_event(row, title, row["started_at"], "waiting"))

    items.sort(key=lambda item: item["_at"], reverse=True)
    for item in items:
        del item["_at"]

    return {
        "run": {
            "id": run["id"],
            "status": run["status"],
            "started_at": started_at.isoformat(),
            "finished_at": run["finished_at"].isoformat() if run.get("finished_at") else None,
        },
        "items": items[:limit],
        "credits": int(spent or 0),
    }


def _title_for(kind: str) -> str:
    entry = registry.get(kind)
    return entry.title if entry else kind


async def preview_email(
    campaign_id: str, workspace_id: str, *, lead_id: str | None = None, step: int = 1
) -> dict[str, Any]:
    """Draft the email a lead would actually receive, without sending it.

    Runs the same writer, the same brand profile and the same step prompt the send loop
    uses, so what you read here is what would go out. Costs credits: it is a real
    generation.
    """
    from core.agents.email_writer import DraftRequest, draft_email

    campaign = await owned(campaign_id, workspace_id)

    blueprint = await campaigns_repo.active_blueprint(campaign_id)
    graph = blueprint["graph"] if blueprint else {"nodes": []}
    node = next(
        (n for n in graph.get("nodes", []) if n.get("kind") == "enroll_sequence"),
        None,
    )
    if node is None:
        raise NotFound("This campaign has no email sequence to preview.")

    steps = (node.get("config") or {}).get("steps") or []
    if not steps:
        raise NotFound("The sequence has no steps.")
    index = max(1, min(step, len(steps))) - 1
    chosen_step = steps[index]

    lead = await leads_repo.random_for_campaign(campaign_id, lead_id=lead_id)
    if lead is None:
        raise NotFound("No leads with an address yet, so there is nothing to write to.")

    mailbox = await sequences_repo.default_mailbox(workspace_id)
    sender_name = str((mailbox or {}).get("display_name") or "")

    brand_row = await brands_repo.resolve_for_campaign(campaign_id)
    draft = await draft_email(
        UsageContext(
            workspace_id=workspace_id, campaign_id=campaign_id, node_id=str(node.get("id"))
        ),
        DraftRequest(
            step_number=index + 1,
            total_steps=len(steps),
            step_label=str(chosen_step.get("label") or ""),
            step_prompt=str(chosen_step.get("prompt") or ""),
            subject_hint=str(chosen_step.get("subject_hint") or ""),
            sender_name=sender_name,
            lead=leads_repo.flatten(lead),
            previous_steps=[],
            campaign_brief=str(campaign.get("goal_prompt") or ""),
            recent_subjects=(
                await sequences_repo.opening_subjects(campaign_id) if index == 0 else []
            ),
        ),
        brand=Brand.from_row(brand_row),
    )

    return {
        "lead": leads_repo.flatten(lead),
        "step": {"number": index + 1, "total": len(steps), "label": chosen_step.get("label")},
        "subject": draft.subject,
        "body_html": draft.body_html,
        "words": draft.words,
        "credits": draft.credits,
        "sender_name": sender_name,
        "has_mailbox": mailbox is not None,
    }


# ─── Approvals ───────────────────────────────────────────────────────────────


async def list_approvals(campaign_id: str, workspace_id: str) -> list[dict[str, Any]]:
    await owned(campaign_id, workspace_id)
    rows = await db.fetch(
        "SELECT * FROM approvals WHERE campaign_id = $1 AND status = 'pending'"
        " AND kind = 'lead_selection' ORDER BY created_at",
        campaign_id,
    )
    out = []
    for row in rows:
        item = dict(row)
        for key in ("id", "workspace_id", "campaign_id", "run_id"):
            if item.get(key):
                item[key] = str(item[key])
        lead_ids = (item.get("payload") or {}).get("lead_ids") or []
        item["leads"] = await leads_repo.get_many(lead_ids)
        out.append(item)
    return out


async def resolve_approval(
    campaign_id: str,
    workspace_id: str,
    user_id: str,
    approval_id: str,
    *,
    lead_ids: list[str],
    approve: bool = True,
) -> dict[str, Any]:
    """Record the user's selection and resume the branch that was waiting on it."""
    await owned(campaign_id, workspace_id)

    # Reply drafts are approvals too, but they belong to the inbox: they have no run to
    # advance, and resolving one here would mark it approved and then fail on run_id.
    row = await db.fetchrow(
        "SELECT * FROM approvals WHERE id = $1 AND kind = 'lead_selection'", approval_id
    )
    if row is None or str(row["campaign_id"]) != campaign_id:
        raise NotFound("Approval not found in this campaign.")
    if row["status"] != "pending":
        raise Conflict("This approval has already been resolved.")

    offered = set((row["payload"] or {}).get("lead_ids") or [])
    # Only leads this approval actually offered may be selected, so a crafted request
    # cannot inject leads from another node or campaign into the sequence.
    selected = [lid for lid in lead_ids if lid in offered] if approve else []

    await db.execute(
        "UPDATE approvals SET status = $2, selection = $3, resolved_by = $4, resolved_at = now()"
        " WHERE id = $1",
        approval_id,
        "approved" if approve else "rejected",
        selected,
        user_id,
    )

    await leads_repo.set_stage(selected, "approved")
    rejected = [lid for lid in offered if lid not in set(selected)]
    await leads_repo.set_stage(rejected, "rejected")
    await drops.record_drops(
        workspace_id,
        run_id=str(row["run_id"]),
        node_id=row["node_id"],
        drops=[(lid, "not_selected_in_review", "") for lid in rejected],
    )

    # `emitted` is what the next node's inspector reads its "in" bucket from, and what a
    # node with two parents reassembles their outputs from. A review resolved without it
    # showed "7 in" on the canvas and "nothing in this bucket" in the panel.
    await db.execute(
        "UPDATE node_runs SET status = 'completed', leads_out = $3, finished_at = now(),"
        " stats = coalesce(stats, '{}'::jsonb) || jsonb_build_object('emitted', $4::jsonb)"
        " WHERE run_id = $1 AND node_id = $2",
        row["run_id"],
        row["node_id"],
        len(selected),
        list(selected),
    )

    await advance_from(workspace_id, campaign_id, str(row["run_id"]), row["node_id"], selected)

    return {"approved": len(selected), "rejected": len(rejected)}
