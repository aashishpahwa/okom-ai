"""Brand profile persistence.

The brand is what makes generated email sound like it came from the customer rather than
from a generic outreach tool. It is researched once at onboarding, corrected by the user,
and read on every send.
"""

from __future__ import annotations

from typing import Any

from core import db
from core.errors import NotFound

EDITABLE_FIELDS = {
    "website_url",
    "company_name",
    "summary",
    "what_we_sell",
    "icp",
    "tone_notes",
    "proof_points",
    "use_in_emails",
}


async def get(brand_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM workspace_brands WHERE id = $1", brand_id)
    if row is None:
        raise NotFound(f"Brand {brand_id} not found")
    return _clean(row)


async def get_default(workspace_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        "SELECT * FROM workspace_brands WHERE workspace_id = $1 AND is_default LIMIT 1",
        workspace_id,
    )
    return _clean(row) if row else None


async def list_for_workspace(workspace_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT * FROM workspace_brands WHERE workspace_id = $1"
        " ORDER BY is_default DESC, created_at",
        workspace_id,
    )
    return [_clean(r) for r in rows]


async def resolve_for_campaign(campaign_id: str) -> dict[str, Any] | None:
    """The brand a campaign should write as.

    A campaign's own brand_id wins; otherwise the workspace default. This is what lets one
    agency workspace run outreach for several clients without mixing up their voices.
    """
    row = await db.fetchrow(
        """
        SELECT b.*
        FROM campaigns c
        LEFT JOIN workspace_brands b
          ON b.id = coalesce(
               c.brand_id,
               (SELECT id FROM workspace_brands
                WHERE workspace_id = c.workspace_id AND is_default LIMIT 1)
             )
        WHERE c.id = $1
        """,
        campaign_id,
    )
    return _clean(row) if row and row["id"] else None


async def update(brand_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Apply user edits.

    Any edit flips `source` to 'edited', which is how the UI knows to stop nudging the user
    to review an auto-generated profile.
    """
    updates = {k: v for k, v in fields.items() if k in EDITABLE_FIELDS and v is not None}
    if not updates:
        return await get(brand_id)

    # Toggling use_in_emails is a preference, not a correction of the research, so it alone
    # should not mark the profile as human-reviewed.
    if set(updates) - {"use_in_emails"}:
        updates["source"] = "edited"

    assignments = ", ".join(f"{key} = ${i + 2}" for i, key in enumerate(updates))
    row = await db.fetchrow(
        f"UPDATE workspace_brands SET {assignments} WHERE id = $1 RETURNING *",  # noqa: S608
        brand_id,
        *updates.values(),
    )
    if row is None:
        raise NotFound(f"Brand {brand_id} not found")
    return _clean(row)


async def set_research_status(brand_id: str, status: str, error: str = "") -> None:
    await db.execute(
        "UPDATE workspace_brands SET research_status = $2, research_error = $3 WHERE id = $1",
        brand_id,
        status,
        error[:2000],
    )


async def apply_research(brand_id: str, profile: dict[str, Any]) -> dict[str, Any]:
    """Write researched values, without trampling anything a human already corrected.

    If the user edited their profile while research was still running, their text wins.
    Overwriting a human correction with a machine guess would be the single most annoying
    thing this feature could do.
    """
    row = await db.fetchrow("SELECT source FROM workspace_brands WHERE id = $1", brand_id)
    if row is None:
        raise NotFound(f"Brand {brand_id} not found")

    if row["source"] == "edited":
        await set_research_status(brand_id, "ready")
        return await get(brand_id)

    updated = await db.fetchrow(
        """
        UPDATE workspace_brands
        SET company_name    = $2,
            summary         = $3,
            what_we_sell    = $4,
            icp             = $5,
            tone_notes      = $6,
            proof_points    = $7,
            research_status = 'ready',
            research_error  = '',
            researched_at   = now()
        WHERE id = $1
        RETURNING *
        """,
        brand_id,
        profile.get("company_name", ""),
        profile.get("summary", ""),
        profile.get("what_we_sell", ""),
        profile.get("icp", ""),
        profile.get("tone_notes", ""),
        list(profile.get("proof_points") or []),
    )
    return _clean(updated)


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in ("id", "workspace_id"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    return out
