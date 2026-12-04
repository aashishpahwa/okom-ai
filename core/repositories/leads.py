"""Lead persistence.

A lead's shape is decided per campaign by the architect agent, so everything beyond
identity lives in a jsonb `data` column. `email` is promoted to its own column because it
is indexed, suppression-checked and sent to — it earns the space.
"""

from __future__ import annotations

from typing import Any

from core import db


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in ("id", "workspace_id", "campaign_id"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    return out


async def upsert_many(
    workspace_id: str,
    campaign_id: str,
    leads: list[dict[str, Any]],
    *,
    source_node_id: str = "",
    stage: str = "discovered",
) -> list[str]:
    """Insert or merge leads by their natural key. Returns the ids touched.

    Merging rather than replacing matters: a research node runs after a discovery node and
    must add its fields to what discovery already found, not overwrite the row.
    """
    if not leads:
        return []

    ids: list[str] = []
    async with db.transaction() as conn:
        for lead in leads:
            key = str(lead.get("external_key") or "").strip()
            if not key:
                continue
            data = {k: v for k, v in lead.items() if k not in {"external_key", "email"}}
            email = str(lead.get("email") or "")

            row = await conn.fetchrow(
                """
                INSERT INTO leads
                    (workspace_id, campaign_id, external_key, data, email, stage, source_node_id)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (campaign_id, external_key) DO UPDATE
                SET data  = leads.data || EXCLUDED.data,
                    email = CASE WHEN EXCLUDED.email <> '' THEN EXCLUDED.email ELSE leads.email END
                RETURNING id
                """,
                workspace_id,
                campaign_id,
                key,
                data,
                email,
                stage,
                source_node_id,
            )
            ids.append(str(row["id"]))
    return ids


async def merge_data(lead_id: str, patch: dict[str, Any], *, email: str = "") -> dict[str, Any]:
    """Add fields to one lead without disturbing what is already there."""
    row = await db.fetchrow(
        """
        UPDATE leads
        SET data  = data || $2,
            email = CASE WHEN $3 <> '' THEN $3 ELSE email END
        WHERE id = $1
        RETURNING *
        """,
        lead_id,
        patch,
        email,
    )
    return _clean(row)


async def set_email_if_empty(lead_id: str, email: str) -> None:
    """Populate the canonical address without replacing one already chosen for the lead."""
    await db.execute(
        "UPDATE leads SET email = $2 WHERE id = $1 AND email = ''",
        lead_id,
        email,
    )


async def get_many(lead_ids: list[str]) -> list[dict[str, Any]]:
    if not lead_ids:
        return []
    rows = await db.fetch("SELECT * FROM leads WHERE id = ANY($1::uuid[])", lead_ids)
    return [_clean(r) for r in rows]


async def with_enrollments(campaign_id: str, leads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach every sequence enrollment to each lead in one query.

    A campaign may have more than one sequence node, so this is deliberately an array
    rather than a flattened status that would silently discard one enrollment.
    """
    lead_ids = [lead["id"] for lead in leads]
    if not lead_ids:
        return leads

    rows = await db.fetch(
        """
        SELECT e.id, e.lead_id, e.sequence_id, s.node_id, s.name AS sequence_name,
               e.status, e.current_step, e.next_run_at, e.stopped_reason,
               count(step.id) AS total_steps
          FROM enrollments e
          JOIN sequences s ON s.id = e.sequence_id
          LEFT JOIN sequence_steps step ON step.sequence_id = e.sequence_id
         WHERE e.lead_id = ANY($1::uuid[])
           AND s.campaign_id = $2
         GROUP BY e.id, e.lead_id, e.sequence_id, s.node_id, s.name,
                  e.status, e.current_step, e.next_run_at, e.stopped_reason
         ORDER BY e.created_at, e.id
        """,
        lead_ids,
        campaign_id,
    )

    by_lead: dict[str, list[dict[str, Any]]] = {lead_id: [] for lead_id in lead_ids}
    for row in rows:
        lead_id = str(row["lead_id"])
        by_lead[lead_id].append(
            {
                "id": str(row["id"]),
                "sequence_id": str(row["sequence_id"]),
                "node_id": row["node_id"],
                "sequence_name": row["sequence_name"],
                "status": row["status"],
                "current_step": int(row["current_step"]),
                "total_steps": int(row["total_steps"]),
                "next_run_at": row["next_run_at"],
                "stopped_reason": row["stopped_reason"],
            }
        )

    return [{**lead, "enrollments": by_lead[lead["id"]]} for lead in leads]


async def list_for_campaign(
    campaign_id: str, *, stage: str | None = None, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    if stage:
        rows = await db.fetch(
            "SELECT * FROM leads WHERE campaign_id = $1 AND stage = $2"
            " ORDER BY created_at LIMIT $3 OFFSET $4",
            campaign_id,
            stage,
            limit,
            offset,
        )
    else:
        rows = await db.fetch(
            "SELECT * FROM leads WHERE campaign_id = $1 ORDER BY created_at LIMIT $2 OFFSET $3",
            campaign_id,
            limit,
            offset,
        )
    return [_clean(r) for r in rows]


# Columns a client may sort by directly. Anything else is treated as a key inside the
# jsonb `data` blob, which is passed as a bind parameter -- so an agent-defined column is
# sortable without any identifier ever being interpolated into SQL.
SORTABLE_COLUMNS = {"created_at", "updated_at", "external_key", "email", "stage", "score"}


async def search_for_campaign(
    campaign_id: str,
    *,
    stage: str | None = None,
    query: str = "",
    sort: str = "created_at",
    order: str = "asc",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """A page of leads, plus how many matched the filter.

    The table needs both totals: "1-50 of 231 matching" and "of 4,120 leads" answer
    different questions, and a table that only knows the filtered count cannot tell the
    user whether their search found little because the filter is narrow or because the
    campaign is empty.
    """
    where = ["campaign_id = $1"]
    params: list[Any] = [campaign_id]

    if stage:
        params.append(stage)
        where.append(f"stage = ${len(params)}")

    if query.strip():
        params.append(f"%{query.strip()}%")
        # jsonb::text catches agent-defined fields, whose names this layer cannot know.
        where.append(
            f"(external_key ILIKE ${len(params)} OR email ILIKE ${len(params)}"
            f" OR data::text ILIKE ${len(params)})"
        )

    clause = " AND ".join(where)
    filtered = int(await db.fetchval(f"SELECT count(*) FROM leads WHERE {clause}", *params) or 0)

    direction = "DESC" if order.lower() == "desc" else "ASC"
    if sort in SORTABLE_COLUMNS:
        order_by = f"{sort} {direction}"
    else:
        # `->>` yields text, so an agent-defined column sorts lexicographically: "100"
        # lands before "20". Left as-is deliberately -- the architect decides these fields
        # per campaign and nothing records whether one is meant to be a number, so casting
        # would be a guess that throws on the first field holding "50-200 staff".
        params.append(sort)
        order_by = f"data ->> ${len(params)} {direction}"

    params += [limit, offset]
    rows = await db.fetch(
        f"SELECT * FROM leads WHERE {clause} ORDER BY {order_by} NULLS LAST,"
        f" created_at ASC LIMIT ${len(params) - 1} OFFSET ${len(params)}",
        *params,
    )
    return {"leads": [_clean(r) for r in rows], "filtered": filtered}


async def get_one(campaign_id: str, lead_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        "SELECT * FROM leads WHERE id = $1 AND campaign_id = $2", lead_id, campaign_id
    )
    return _clean(row) if row else None


async def all_for_export(
    campaign_id: str, *, stage: str | None = None, query: str | None = None
) -> list[dict[str, Any]]:
    """Every lead matching the table's filter, unpaginated, for a CSV download.

    Exports are the one place a hard page limit is wrong: a half-exported file looks
    complete and is silently missing rows. The filter is the same one the table uses,
    so what is downloaded is what is on screen.
    """
    where = ["campaign_id = $1"]
    params: list[Any] = [campaign_id]
    if stage:
        params.append(stage)
        where.append(f"stage = ${len(params)}")
    if query and query.strip():
        params.append(f"%{query.strip()}%")
        where.append(
            f"(external_key ILIKE ${len(params)} OR email ILIKE ${len(params)}"
            f" OR data::text ILIKE ${len(params)})"
        )
    rows = await db.fetch(
        f"SELECT * FROM leads WHERE {' AND '.join(where)} ORDER BY created_at", *params
    )
    return [_clean(r) for r in rows]


async def random_for_campaign(
    campaign_id: str, *, lead_id: str | None = None
) -> dict[str, Any] | None:
    """One lead worth previewing an email to.

    Random rather than first, because a preview is a spot check: the first lead is the one
    you have already looked at, and it is rarely the one that exposes a bad template.
    Restricted to leads that have an address, since those are the ones that would be sent.
    """
    if lead_id:
        row = await db.fetchrow(
            "SELECT * FROM leads WHERE id = $1 AND campaign_id = $2", lead_id, campaign_id
        )
        return _clean(row) if row else None

    row = await db.fetchrow(
        """
        SELECT * FROM leads
         WHERE campaign_id = $1 AND email <> ''
         ORDER BY random()
         LIMIT 1
        """,
        campaign_id,
    )
    return _clean(row) if row else None


async def count_for_campaign(campaign_id: str) -> int:
    return int(
        await db.fetchval("SELECT count(*) FROM leads WHERE campaign_id = $1", campaign_id) or 0
    )


async def set_stage(lead_ids: list[str], stage: str) -> None:
    if not lead_ids:
        return
    await db.execute("UPDATE leads SET stage = $2 WHERE id = ANY($1::uuid[])", lead_ids, stage)


async def record_event(
    workspace_id: str, lead_id: str, event_type: str, node_id: str = "", payload: dict | None = None
) -> None:
    await db.execute(
        "INSERT INTO lead_events (workspace_id, lead_id, event_type, node_id, payload)"
        " VALUES ($1, $2, $3, $4, $5)",
        workspace_id,
        lead_id,
        event_type,
        node_id,
        payload or {},
    )


async def record_event_once(
    workspace_id: str,
    lead_id: str,
    event_type: str,
    node_id: str = "",
    payload: dict | None = None,
) -> None:
    """Record an idempotent node outcome, including across a retried node job."""
    await db.execute(
        """
        INSERT INTO lead_events (workspace_id, lead_id, event_type, node_id, payload)
        SELECT $1, $2, $3, $4, $5
         WHERE NOT EXISTS (
           SELECT 1 FROM lead_events
            WHERE lead_id = $2 AND event_type = $3 AND node_id = $4 AND payload = $5
         )
        """,
        workspace_id,
        lead_id,
        event_type,
        node_id,
        payload or {},
    )


async def record_events(
    workspace_id: str, lead_ids: list[str], event_type: str, payload: dict | None = None
) -> None:
    """One event on many leads in one statement: a send review decides on dozens at once."""
    if not lead_ids:
        return
    await db.execute(
        "INSERT INTO lead_events (workspace_id, lead_id, event_type, payload)"
        " SELECT $1, lead_id, $3, $4 FROM unnest($2::uuid[]) AS lead_id",
        workspace_id,
        lead_ids,
        event_type,
        payload or {},
    )


def flatten(lead: dict[str, Any]) -> dict[str, Any]:
    """A lead as the agents see it: jsonb fields lifted to the top level."""
    out = dict(lead.get("data") or {})
    out["external_key"] = lead.get("external_key", "")
    if lead.get("email"):
        out["email"] = lead["email"]
    return out
