"""Campaign, blueprint and lead-schema persistence."""

from __future__ import annotations

from typing import Any

from core import db
from core.errors import Conflict, NotFound
from core.nodes import blueprint as bp


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in (
        "id",
        "workspace_id",
        "campaign_id",
        "brand_id",
        "active_blueprint_id",
        "created_by",
        "blueprint_id",
        "run_id",
    ):
        if out.get(key) is not None:
            out[key] = str(out[key])
    return out


async def create(
    workspace_id: str,
    name: str,
    goal_prompt: str,
    *,
    created_by: str | None = None,
    brand_id: str | None = None,
) -> dict[str, Any]:
    row = await db.fetchrow(
        """
        INSERT INTO campaigns (workspace_id, name, goal_prompt, created_by, brand_id)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING *
        """,
        workspace_id,
        name.strip() or "Untitled campaign",
        goal_prompt,
        created_by,
        brand_id,
    )
    return _clean(row)


async def get(campaign_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM campaigns WHERE id = $1", campaign_id)
    if row is None:
        raise NotFound(f"Campaign {campaign_id} not found")
    return _clean(row)


async def list_for_workspace(workspace_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT c.*,
               (SELECT count(*) FROM leads l WHERE l.campaign_id = c.id) AS lead_count,
               -- People a finished run is holding until someone approves them. A campaign
               -- that reads "completed" with nobody emailed yet has to say so in the list.
               (SELECT count(*)
                  FROM enrollments e JOIN sequences s ON s.id = e.sequence_id
                 WHERE s.campaign_id = c.id AND e.status = 'paused') AS awaiting_send
        FROM campaigns c
        WHERE c.workspace_id = $1
        ORDER BY c.created_at DESC
        """,
        workspace_id,
    )
    return [_clean(r) for r in rows]


async def update(campaign_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {"name", "status", "brand_id", "budget_credits", "goal_prompt"}
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return await get(campaign_id)

    assignments = ", ".join(f"{key} = ${i + 2}" for i, key in enumerate(updates))
    row = await db.fetchrow(
        f"UPDATE campaigns SET {assignments} WHERE id = $1 RETURNING *",  # noqa: S608
        campaign_id,
        *updates.values(),
    )
    if row is None:
        raise NotFound(f"Campaign {campaign_id} not found")
    return _clean(row)


# ─── Blueprints ──────────────────────────────────────────────────────────────


async def save_blueprint(
    campaign_id: str,
    graph: dict[str, Any],
    *,
    authored_by: str = "agent",
    note: str = "",
    estimated_credits: int = 0,
    created_by: str | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    """Store a new blueprint version and optionally make it the active one.

    Always a new version, never an update in place: a run pins the blueprint it started
    with, so editing one that a campaign is executing would change the graph underneath a
    running worker.
    """
    validated = bp.validate(graph)

    async with db.transaction() as conn:
        version = await conn.fetchval(
            "SELECT coalesce(max(version), 0) + 1 FROM campaign_blueprints WHERE campaign_id = $1",
            campaign_id,
        )
        row = await conn.fetchrow(
            """
            INSERT INTO campaign_blueprints
                (campaign_id, version, graph, authored_by, note, estimated_credits, created_by)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING *
            """,
            campaign_id,
            version,
            graph,
            authored_by,
            note,
            estimated_credits,
            created_by,
        )

        if activate:
            await conn.execute(
                "UPDATE campaigns SET active_blueprint_id = $2, status = 'ready' WHERE id = $1",
                campaign_id,
                row["id"],
            )

        # The lead table's columns come from the blueprint, so they are refreshed together.
        await conn.execute(
            """
            INSERT INTO lead_schemas (campaign_id, fields) VALUES ($1, $2)
            ON CONFLICT (campaign_id) DO UPDATE SET fields = EXCLUDED.fields
            """,
            campaign_id,
            validated.declared_fields(),
        )

    return _clean(row)


async def get_blueprint(blueprint_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM campaign_blueprints WHERE id = $1", blueprint_id)
    if row is None:
        raise NotFound(f"Blueprint {blueprint_id} not found")
    return _clean(row)


async def active_blueprint(campaign_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        """
        SELECT b.* FROM campaign_blueprints b
        JOIN campaigns c ON c.active_blueprint_id = b.id
        WHERE c.id = $1
        """,
        campaign_id,
    )
    return _clean(row) if row else None


async def list_blueprints(campaign_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT id, version, authored_by, note, estimated_credits, created_at"
        " FROM campaign_blueprints WHERE campaign_id = $1 ORDER BY version DESC",
        campaign_id,
    )
    return [_clean(r) for r in rows]


async def lead_schema(campaign_id: str) -> list[dict[str, Any]]:
    fields = await db.fetchval(
        "SELECT fields FROM lead_schemas WHERE campaign_id = $1", campaign_id
    )
    return list(fields or [])


# ─── Runs ────────────────────────────────────────────────────────────────────


async def start_run(campaign_id: str, workspace_id: str, blueprint_id: str) -> dict[str, Any]:
    """Open a run and materialise every planned node before work is queued.

    A missing node-run row used to mean either "the graph has not reached this node" or
    "this node does not exist in the run".  Creating the complete pending set in the same
    transaction as the run gives the monitor an unambiguous state from its first poll.
    """
    existing = await db.fetchval(
        "SELECT id FROM campaign_runs WHERE campaign_id = $1 AND status = 'running'",
        campaign_id,
    )
    if existing:
        raise Conflict("This campaign is already running.")

    async with db.transaction() as conn:
        blueprint = await conn.fetchrow(
            "SELECT graph FROM campaign_blueprints WHERE id = $1 AND campaign_id = $2",
            blueprint_id,
            campaign_id,
        )
        if blueprint is None:
            raise NotFound(f"Blueprint {blueprint_id} not found for campaign {campaign_id}")
        graph = bp.validate(blueprint["graph"])

        row = await conn.fetchrow(
            """
            INSERT INTO campaign_runs (workspace_id, campaign_id, blueprint_id)
            VALUES ($1, $2, $3) RETURNING *
            """,
            workspace_id,
            campaign_id,
            blueprint_id,
        )
        await conn.executemany(
            """
            INSERT INTO node_runs
                (workspace_id, run_id, campaign_id, node_id, kind, status)
            VALUES ($1, $2, $3, $4, $5, 'pending')
            """,
            [
                (workspace_id, row["id"], campaign_id, node["id"], node["kind"])
                for node in graph.nodes
            ],
        )
        await conn.execute(
            "UPDATE campaigns SET status = 'running', started_at = now() WHERE id = $1",
            campaign_id,
        )
    return _clean(row)


async def get_run(run_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM campaign_runs WHERE id = $1", run_id)
    if row is None:
        raise NotFound(f"Run {run_id} not found")
    return _clean(row)


async def latest_run(campaign_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        "SELECT * FROM campaign_runs WHERE campaign_id = $1 ORDER BY started_at DESC LIMIT 1",
        campaign_id,
    )
    return _clean(row) if row else None


async def finish_run(run_id: str, status: str = "completed", error: str = "") -> None:
    async with db.transaction() as conn:
        campaign_id = await conn.fetchval(
            "UPDATE campaign_runs SET status = $2, error = $3, finished_at = now()"
            " WHERE id = $1 RETURNING campaign_id",
            run_id,
            status,
            error[:2000],
        )
        if campaign_id:
            await conn.execute(
                "UPDATE campaigns SET status = $2, completed_at = now() WHERE id = $1",
                campaign_id,
                "completed" if status == "completed" else "failed",
            )


async def pause_run(run_id: str, error: str = "") -> None:
    """Pause a run in place, distinct from finish_run: the run is not over, just held.

    Used when budget_guard trips. Reuses the manual-pause status so the existing Resume
    flow -- which replays the run's unfinished frontier -- is also how a paused-for-budget
    campaign continues once the user raises its cap.
    """
    async with db.transaction() as conn:
        campaign_id = await conn.fetchval(
            "UPDATE campaign_runs SET status = 'paused', error = $2 WHERE id = $1"
            " RETURNING campaign_id",
            run_id,
            error[:2000],
        )
        if campaign_id:
            await conn.execute("UPDATE campaigns SET status = 'paused' WHERE id = $1", campaign_id)


async def node_runs(run_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch("SELECT * FROM node_runs WHERE run_id = $1 ORDER BY created_at", run_id)
    return [_clean(r) for r in rows]


async def stage_counts(campaign_id: str) -> dict[str, int]:
    """How many leads sit at each stage, for the filter chips above the lead table.

    Counted in one grouped query rather than one query per chip: seven round trips to
    label seven buttons is the kind of thing that makes a table feel slow for no reason.
    """
    rows = await db.fetch(
        "SELECT stage, count(*) AS n FROM leads WHERE campaign_id = $1 GROUP BY stage",
        campaign_id,
    )
    return {row["stage"]: int(row["n"]) for row in rows}


async def sequences_with_stats(campaign_id: str) -> list[dict[str, Any]]:
    """Each sequence in a campaign, its steps, and what each step achieved.

    Per-step sends and replies are what turn a sequence editor into something worth
    opening twice: the second follow-up either earns its place in the sequence or it does
    not, and only the numbers say which.
    """
    sequences = await db.fetch(
        """
        SELECT s.id, s.node_id, s.name, s.mailbox_id, s.created_at,
               effective_mailbox.email AS mailbox_email,
               effective_mailbox.id IS DISTINCT FROM s.mailbox_id AS mailbox_is_fallback
        FROM sequences s
        LEFT JOIN LATERAL (
            SELECT m.id, m.email
              FROM mailboxes m
             WHERE m.workspace_id = s.workspace_id
               AND m.status = 'active'
             ORDER BY (m.id = s.mailbox_id) DESC, m.created_at
             LIMIT 1
        ) effective_mailbox ON true
        WHERE s.campaign_id = $1
        ORDER BY s.created_at
        """,
        campaign_id,
    )

    out: list[dict[str, Any]] = []
    for sequence in sequences:
        steps = await db.fetch(
            """
            SELECT st.step_number, st.label, st.delay_days, st.prompt, st.subject_hint,
                   count(msg.id) FILTER (WHERE msg.status = 'sent')        AS sent,
                   count(msg.id) FILTER (WHERE msg.opened_at IS NOT NULL)  AS opened,
                   count(msg.id) FILTER (WHERE msg.replied_at IS NOT NULL) AS replied
            FROM sequence_steps st
            LEFT JOIN messages msg
              ON msg.campaign_id = $2
             AND msg.direction = 'outbound'
             AND msg.step_number = st.step_number
            WHERE st.sequence_id = $1
            GROUP BY st.step_number, st.label, st.delay_days, st.prompt, st.subject_hint
            ORDER BY st.step_number
            """,
            sequence["id"],
            campaign_id,
        )
        enrolled = await db.fetchrow(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE status = 'active')  AS active,
                   count(*) FILTER (WHERE status = 'paused')  AS held,
                   count(*) FILTER (WHERE status = 'completed') AS completed,
                   count(*) FILTER (WHERE status = 'replied') AS replied,
                   count(*) FILTER (WHERE status = 'bounced') AS bounced,
                   count(*) FILTER (WHERE status = 'unsubscribed') AS unsubscribed,
                   count(*) FILTER (WHERE status = 'failed') AS failed,
                   count(*) FILTER (WHERE status = 'declined') AS declined
            FROM enrollments WHERE sequence_id = $1
            """,
            sequence["id"],
        )
        out.append(
            {
                "id": str(sequence["id"]),
                "node_id": sequence["node_id"],
                "name": sequence["name"],
                "mailbox_email": sequence["mailbox_email"],
                "mailbox_is_fallback": bool(
                    sequence["mailbox_email"] and sequence["mailbox_is_fallback"]
                ),
                "enrolled": (
                    {
                        key: int(enrolled[key] or 0)
                        for key in (
                            "total",
                            "active",
                            "held",
                            "completed",
                            "replied",
                            "bounced",
                            "unsubscribed",
                            "failed",
                            "declined",
                        )
                    }
                    if enrolled
                    else dict.fromkeys(
                        (
                            "total",
                            "active",
                            "held",
                            "completed",
                            "replied",
                            "bounced",
                            "unsubscribed",
                            "failed",
                            "declined",
                        ),
                        0,
                    )
                ),
                "steps": [
                    {
                        "step_number": int(step["step_number"]),
                        "label": step["label"],
                        "delay_days": int(step["delay_days"]),
                        "prompt": step["prompt"],
                        "subject_hint": step["subject_hint"],
                        "sent": int(step["sent"] or 0),
                        "opened": int(step["opened"] or 0),
                        "replied": int(step["replied"] or 0),
                    }
                    for step in steps
                ],
            }
        )
    return out
