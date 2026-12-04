"""Workspace use cases shared by the settings screen and the MCP tools."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.errors import ValidationError
from core.queue import queue
from core.repositories import brands, workspaces
from core.repositories.replies import AUTO_SEND_LABELS
from worker.handlers.brand import JOB_KIND as BRAND_RESEARCH_JOB


def validate_settings(fields: dict[str, Any]) -> dict[str, Any]:
    """The rules a settings change must pass, whichever door it comes through."""
    # Any hour pairs with any other: start < end is a working day, start > end crosses
    # midnight, and start == end means around the clock. See core.mail.window.
    for key in ("send_window_start", "send_window_end"):
        value = fields.get(key)
        if value is not None and not 0 <= int(value) <= 23:
            raise ValidationError(f"{key} must be an hour from 0 to 23.")
    zone = fields.get("timezone")
    if zone is not None:
        # The send tick and the negotiator both fall back to UTC on a zone they cannot
        # load, silently. Refusing here keeps "sends inside working hours" true.
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValidationError(f"{zone!r} is not a known timezone.") from None
    labels = fields.get("reply_auto_send_labels")
    if labels is not None:
        unknown = sorted(set(labels) - set(AUTO_SEND_LABELS))
        if unknown:
            raise ValidationError(
                f"Auto-send is only available for {', '.join(AUTO_SEND_LABELS)}; "
                f"got {', '.join(unknown)}."
            )
        fields["reply_auto_send_labels"] = sorted(set(labels), key=AUTO_SEND_LABELS.index)
    return fields


async def update_settings(workspace_id: str, **fields: Any) -> dict[str, Any]:
    return await workspaces.update_settings(workspace_id, **validate_settings(dict(fields)))


async def rerun_brand_research(workspace_id: str, brand_id: str) -> dict[str, Any]:
    """Re-research the site, for when positioning changes.

    This will not overwrite a profile the user has already edited by hand; see
    brands.apply_research.
    """
    brand = await brands.get(brand_id)
    if brand["workspace_id"] != workspace_id:
        from core.errors import NotFound

        raise NotFound(f"Brand {brand_id} not found in this workspace")
    if not (brand.get("website_url") or "").strip():
        raise ValidationError("Add a website before running research.")

    await brands.set_research_status(brand_id, "pending")
    await queue.enqueue(
        BRAND_RESEARCH_JOB,
        {"brand_id": brand_id},
        workspace_id=workspace_id,
        priority=10,
        dedupe_key=f"brand.research:{brand_id}",
    )
    return await brands.get(brand_id)
