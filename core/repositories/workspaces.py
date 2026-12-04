"""Workspace and membership persistence.

The repository layer is where tenancy is enforced for the service-role connections used by
the API and worker. RLS is the second line of defence for anything reaching Postgres as an
end user; it is not the only one, because these processes connect with a role that bypasses
it.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from core import db
from core.billing import credits
from core.config import get_settings
from core.errors import Conflict, Forbidden, NotFound

ROLE_RANK = {"member": 0, "admin": 1, "owner": 2}


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "workspace"
    # Slugs are user-visible and globally unique; a short random suffix avoids a retry loop
    # on collision and stops one tenant from probing which workspace names exist.
    return f"{base}-{secrets.token_hex(3)}"


async def create(
    name: str,
    owner_user_id: str,
    *,
    credit_grant: int | None = None,
    website_url: str = "",
) -> dict[str, Any]:
    """Create a workspace with its owner, signup credits and a default brand.

    All four writes share one transaction. A workspace without its owner membership row
    would be permanently unreachable — nobody could satisfy is_member() to read it.

    The signup grant is per account, not per workspace: an account can only ever claim it
    once, on whichever workspace it creates first. Without this, anyone could mint another
    round of free credits just by creating another workspace.
    """
    grant = credit_grant if credit_grant is not None else get_settings().signup_credit_grant

    async with db.transaction() as conn:
        row = await conn.fetchrow(
            "INSERT INTO workspaces (name, slug) VALUES ($1, $2) RETURNING *",
            name.strip() or "My Workspace",
            slugify(name),
        )
        workspace_id = str(row["id"])

        await conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner')",
            workspace_id,
            owner_user_id,
        )

        if grant > 0:
            # Claims the grant for this account under a row lock: only the transaction that
            # actually flips signup_credit_granted_at from NULL goes on to credit anything,
            # so two concurrent first workspaces for the same brand-new account cannot both
            # win the race and double the grant.
            claimed = await conn.fetchval(
                """
                UPDATE app_users SET signup_credit_granted_at = now()
                WHERE id = $1 AND signup_credit_granted_at IS NULL
                RETURNING id
                """,
                owner_user_id,
            )
            if claimed is not None:
                await credits.grant(
                    workspace_id, grant, reason="signup_grant", ref_type="signup", conn=conn
                )

        # Created even when no website was given: onboarding needs a row to attach the
        # research job and the use_in_emails toggle to.
        await conn.execute(
            """
            INSERT INTO workspace_brands (workspace_id, is_default, website_url, research_status)
            VALUES ($1, true, $2, $3)
            """,
            workspace_id,
            website_url.strip(),
            "pending" if website_url.strip() else "skipped",
        )

        fresh = await conn.fetchrow("SELECT * FROM workspaces WHERE id = $1", workspace_id)

    result = dict(fresh)
    result["id"] = str(result["id"])
    return result


async def get(workspace_id: str) -> dict[str, Any]:
    row = await db.fetchrow("SELECT * FROM workspaces WHERE id = $1", workspace_id)
    if row is None:
        raise NotFound(f"Workspace {workspace_id} not found")
    out = dict(row)
    out["id"] = str(out["id"])
    return out


async def list_for_user(user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT w.*, m.role
        FROM workspaces w
        JOIN workspace_members m ON m.workspace_id = w.id
        WHERE m.user_id = $1
        ORDER BY w.created_at
        """,
        user_id,
    )
    out = []
    for row in rows:
        item = dict(row)
        item["id"] = str(item["id"])
        out.append(item)
    return out


async def role_of(workspace_id: str, user_id: str) -> str | None:
    return await db.fetchval(
        "SELECT role FROM workspace_members WHERE workspace_id = $1 AND user_id = $2",
        workspace_id,
        user_id,
    )


async def require_member(workspace_id: str, user_id: str, *, minimum_role: str = "member") -> str:
    """Assert membership and return the caller's role.

    Every workspace-scoped API request goes through this. Raising Forbidden rather than
    NotFound for a non-member of an existing workspace is a deliberate trade: the endpoint
    already requires a workspace id the caller had to obtain somehow.
    """
    role = await role_of(workspace_id, user_id)
    if role is None:
        raise Forbidden("You are not a member of this workspace.")
    if ROLE_RANK.get(role, -1) < ROLE_RANK.get(minimum_role, 99):
        raise Forbidden(f"This action requires the {minimum_role} role or higher.")
    return role


async def add_member(workspace_id: str, user_id: str, role: str = "member") -> dict[str, Any]:
    if role not in ROLE_RANK:
        raise Conflict(f"Unknown role {role!r}")
    row = await db.fetchrow(
        """
        INSERT INTO workspace_members (workspace_id, user_id, role)
        VALUES ($1, $2, $3)
        ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = EXCLUDED.role
        RETURNING *
        """,
        workspace_id,
        user_id,
        role,
    )
    return dict(row)


async def list_members(workspace_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT m.user_id, m.role, m.created_at, u.email, u.name
        FROM workspace_members m
        LEFT JOIN app_users u ON u.id = m.user_id
        WHERE m.workspace_id = $1
        ORDER BY m.created_at
        """,
        workspace_id,
    )
    # asyncpg hands back uuid.UUID; the response model wants a string, and a UUID here is
    # a 500 on the Team page, not a type nit.
    return [{**dict(row), "user_id": str(row["user_id"])} for row in rows]


async def remove_member(workspace_id: str, user_id: str) -> None:
    # Removing the last owner would strand the workspace: no one left could manage billing,
    # invite members, or delete it.
    role = await role_of(workspace_id, user_id)
    if role is None:
        raise NotFound("That person is not a member of this workspace.")
    if role == "owner":
        owners = await db.fetchval(
            "SELECT count(*) FROM workspace_members WHERE workspace_id = $1 AND role = 'owner'",
            workspace_id,
        )
        if int(owners or 0) <= 1:
            raise Conflict("Cannot remove the only owner of a workspace.")

    await db.execute(
        "DELETE FROM workspace_members WHERE workspace_id = $1 AND user_id = $2",
        workspace_id,
        user_id,
    )


async def update_settings(workspace_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {
        "name",
        "timezone",
        "send_window_start",
        "send_window_end",
        "send_on_weekends",
        "reply_auto_send_labels",
    }
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return await get(workspace_id)

    assignments = ", ".join(f"{key} = ${i + 2}" for i, key in enumerate(updates))
    row = await db.fetchrow(
        f"UPDATE workspaces SET {assignments} WHERE id = $1 RETURNING *",  # noqa: S608
        workspace_id,
        *updates.values(),
    )
    if row is None:
        raise NotFound(f"Workspace {workspace_id} not found")
    out = dict(row)
    out["id"] = str(out["id"])
    return out
