"""Who am I, which workspaces, credits, settings, brand, mailboxes, suppressions."""

from __future__ import annotations

from typing import Any

from api.mcp.auth import current_actor, visible_workspaces
from api.mcp.tooling import okom_tool, page, workspace_for
from api.services import workspaces as workspaces_service
from core import db
from core.billing import credits
from core.errors import NotFound, ValidationError
from core.nodes import registry
from core.providers.credentials import resolve as resolve_credentials
from core.repositories import analytics, brands, workspaces
from core.repositories import sequences as sequences_repo
from core.repositories.agent_access import SCOPE_READ, SCOPE_WRITE

WORKSPACE_FIELDS = (
    "id",
    "name",
    "slug",
    "plan",
    "credit_balance",
    "timezone",
    "send_window_start",
    "send_window_end",
    "send_on_weekends",
    "reply_auto_send_labels",
    "role",
    "created_at",
)


def _workspace_view(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in WORKSPACE_FIELDS if key in row}


@okom_tool(SCOPE_READ, title="Who am I", read_only=True, idempotent=True)
async def okom_whoami() -> dict[str, Any]:
    """Start here. Returns the signed-in person, what this connection is allowed to do,
    and every workspace they belong to with its credit balance.

    Every other tool takes a workspace_id from this list. When there is exactly one
    workspace, the other tools default to it and workspace_id may be omitted.
    """
    actor = current_actor()
    rows = await visible_workspaces(actor)
    return {
        "user": {"id": actor.user.id, "email": actor.user.email, "name": actor.user.name},
        "connection": {
            "client": actor.client_name,
            "scopes": actor.scopes,
            "limited_to_workspace": actor.workspace_id,
        },
        "workspaces": [_workspace_view(row) for row in rows],
    }


@okom_tool(SCOPE_READ, title="List workspaces", read_only=True, idempotent=True)
async def okom_list_workspaces() -> dict[str, Any]:
    """The workspaces the caller belongs to, with role and credit balance."""
    rows = await visible_workspaces(current_actor())
    return {"items": [_workspace_view(row) for row in rows], "count": len(rows)}


@okom_tool(SCOPE_READ, title="Workspace overview", read_only=True, idempotent=True)
async def okom_get_overview(workspace_id: str | None = None) -> dict[str, Any]:
    """The dashboard in one call: campaign counts by status, leads by stage, sends and
    replies over the last weeks, credit balance and recent spend. Use it to answer
    "how is outreach going" before drilling into one campaign.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await analytics.workspace_overview(ctx.workspace_id)


@okom_tool(SCOPE_READ, title="Credits", read_only=True, idempotent=True)
async def okom_get_credits(workspace_id: str | None = None, limit: int = 20) -> dict[str, Any]:
    """The workspace's credit balance and its most recent ledger entries. One credit is
    one US cent. Check this before a run when the estimate is close to the balance.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    limit = max(1, min(limit, 100))
    balance = await credits.balance(ctx.workspace_id)
    rows = await db.fetch(
        """
        SELECT delta, balance_after, reason, ref_type, created_at
        FROM credit_ledger WHERE workspace_id = $1
        ORDER BY created_at DESC LIMIT $2
        """,
        ctx.workspace_id,
        limit,
    )
    return {"balance": balance, "recent": db.to_dicts(rows)}


@okom_tool(SCOPE_READ, title="Node kinds", read_only=True, idempotent=True)
async def okom_list_node_kinds(workspace_id: str | None = None) -> dict[str, Any]:
    """The vocabulary a campaign is built from: every node kind with its description,
    config JSON schema, the lead fields it emits, and its cost per lead. Read this before
    writing or editing a blueprint with okom_save_blueprint. Kinds whose provider has no
    key in this workspace are marked unavailable.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    kinds = registry.describe_all(await resolve_credentials(ctx.workspace_id))
    return {"kinds": kinds, "count": len(kinds)}


@okom_tool(SCOPE_READ, title="Workspace settings", read_only=True, idempotent=True)
async def okom_get_settings(workspace_id: str | None = None) -> dict[str, Any]:
    """Sending rules for the workspace: timezone, the daily sending window (hours on a 24
    hour clock), whether weekends send, and which reply labels the negotiator may answer
    without a human approving the draft.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    row = await workspaces.get(ctx.workspace_id)
    row["role"] = ctx.role
    return _workspace_view(row)


@okom_tool(SCOPE_WRITE, title="Update workspace settings", idempotent=True)
async def okom_update_settings(
    workspace_id: str | None = None,
    name: str | None = None,
    timezone: str | None = None,
    send_window_start: int | None = None,
    send_window_end: int | None = None,
    send_on_weekends: bool | None = None,
    reply_auto_send_labels: list[str] | None = None,
) -> dict[str, Any]:
    """Change sending rules. Needs the admin or owner role. timezone is an IANA name such
    as Europe/London; the window is two hours on a 24 hour clock and must start before it
    ends; reply_auto_send_labels may only contain interested, objection and not_now.
    Only the fields you pass change.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    await workspaces.require_member(ctx.workspace_id, ctx.user.id, minimum_role="admin")
    row = await workspaces_service.update_settings(
        ctx.workspace_id,
        name=name,
        timezone=timezone,
        send_window_start=send_window_start,
        send_window_end=send_window_end,
        send_on_weekends=send_on_weekends,
        reply_auto_send_labels=reply_auto_send_labels,
    )
    row["role"] = ctx.role
    return _workspace_view(row)


# ─── Brand ───────────────────────────────────────────────────────────────────


async def _default_brand(workspace_id: str) -> dict[str, Any]:
    brand = await brands.get_default(workspace_id)
    if brand is None:
        raise NotFound("This workspace has no brand profile yet.")
    return brand


@okom_tool(SCOPE_READ, title="Brand profile", read_only=True, idempotent=True)
async def okom_get_brand(workspace_id: str | None = None) -> dict[str, Any]:
    """The brand profile every email is written from: what the company sells, who it is
    for, tone notes and proof points. Read it before planning a campaign so the brief
    matches what the writer already knows.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    return await _default_brand(ctx.workspace_id)


@okom_tool(SCOPE_WRITE, title="Update brand profile", idempotent=True)
async def okom_update_brand(
    workspace_id: str | None = None,
    company_name: str | None = None,
    summary: str | None = None,
    what_we_sell: str | None = None,
    icp: str | None = None,
    tone_notes: str | None = None,
    proof_points: list[str] | None = None,
    use_in_emails: bool | None = None,
) -> dict[str, Any]:
    """Correct the brand profile. This is the highest-leverage edit in the product: it
    feeds every email the workspace sends. Only the fields you pass change. Confirm the
    wording with the person before saving; the writer takes it literally.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    brand = await _default_brand(ctx.workspace_id)
    fields = {
        key: value
        for key, value in {
            "company_name": company_name,
            "summary": summary,
            "what_we_sell": what_we_sell,
            "icp": icp,
            "tone_notes": tone_notes,
            "proof_points": proof_points,
            "use_in_emails": use_in_emails,
        }.items()
        if value is not None
    }
    if not fields:
        raise ValidationError("Nothing to update.")
    return await brands.update(brand["id"], fields)


@okom_tool(SCOPE_WRITE, title="Re-research the brand", open_world=True)
async def okom_research_brand(workspace_id: str | None = None) -> dict[str, Any]:
    """Queue a fresh read of the company website to rebuild the brand profile. Runs in
    the background; poll okom_get_brand for research_status. Will not overwrite fields
    a person has edited by hand.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    brand = await _default_brand(ctx.workspace_id)
    return await workspaces_service.rerun_brand_research(ctx.workspace_id, brand["id"])


# ─── Mailboxes and suppressions ──────────────────────────────────────────────


@okom_tool(SCOPE_READ, title="Mailboxes", read_only=True, idempotent=True)
async def okom_list_mailboxes(workspace_id: str | None = None) -> dict[str, Any]:
    """The sending mailboxes: address, status, daily cap, how many went out today, the
    warm-up ramp, and when replies were last read. Credentials are never returned.
    Connecting a mailbox needs a password or a Google sign-in, so it happens in the app.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    rows = await sequences_repo.list_mailboxes(ctx.workspace_id)
    return {"items": rows, "count": len(rows)}


@okom_tool(SCOPE_READ, title="Suppression list", read_only=True, idempotent=True)
async def okom_list_suppressions(
    workspace_id: str | None = None, limit: int = 100, offset: int = 0
) -> dict[str, Any]:
    """Addresses and domains the workspace will never email: unsubscribes, bounces, and
    manual blocks. Newest first.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    limit = max(1, min(limit, 500))
    rows = await sequences_repo.list_suppressions(ctx.workspace_id, limit=500)
    return page(rows[offset : offset + limit], total=len(rows), limit=limit, offset=offset)


@okom_tool(SCOPE_WRITE, title="Block an address or domain", idempotent=True)
async def okom_add_suppression(
    workspace_id: str | None = None, email: str = "", domain: str = "", note: str = ""
) -> dict[str, Any]:
    """Add one email address or one whole domain to the suppression list. Anything
    already enrolled to that address stops at its next step. Pass exactly one of email
    or domain.
    """
    ctx = await workspace_for(current_actor(), workspace_id)
    email = email.strip().lower()
    domain = domain.strip().lower().lstrip("@")
    if not email and not domain:
        raise ValidationError("Give an email address or a domain to block.")
    if email and ("@" not in email or " " in email):
        raise ValidationError(f"{email!r} is not an email address.")
    if domain and ("." not in domain or "@" in domain or " " in domain):
        raise ValidationError(f"{domain!r} is not a domain.")
    await sequences_repo.suppress(
        ctx.workspace_id, email=email, domain=domain, reason="manual", note=note.strip()
    )
    return {"blocked": email or domain, "kind": "email" if email else "domain"}
