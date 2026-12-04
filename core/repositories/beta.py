"""Closed-beta access requests and invite codes.

The lifecycle is one row moving through four states (see the migration). Everything an
operator does happens through `invite` and `decline`; everything a visitor or user does
happens through `request_access` and `redeem`. The API's workspace gate asks `has_access`.
"""

from __future__ import annotations

import secrets
from typing import Any

from core import db
from core.errors import Conflict, NotFound
from core.queue import queue

VOLUME_BUCKETS = ("under 500", "500 to 2000", "2000 to 10000", "over 10000")


# Job kind the worker handles in worker/handlers/beta_mail.py.
INVITE_EMAIL_JOB = "beta.invite_email"


def _row(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["id"] = str(out["id"])
    if out.get("redeemed_by_user_id") is not None:
        out["redeemed_by_user_id"] = str(out["redeemed_by_user_id"])
    return out


def new_invite_code() -> str:
    # Upper-case, no ambiguous glyphs, grouped for reading out over a call. 20 bits per
    # group, four groups: plenty for a list that will never exceed a few thousand rows.
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    groups = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4)]
    return "OKOM-" + "-".join(groups)


async def request_access(
    email: str,
    *,
    name: str = "",
    company: str = "",
    website: str = "",
    use_case: str = "",
    monthly_volume: str = "",
) -> dict[str, Any]:
    """Record a request from the public form.

    Idempotent per address: a second submission refreshes the details and leaves the
    status alone, so re-applying can neither duplicate a row nor undo an invite.
    """
    row = await db.fetchrow(
        """
        INSERT INTO beta_access_requests (email, name, company, website, use_case, monthly_volume)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (lower(email)) DO UPDATE SET
            name           = CASE WHEN EXCLUDED.name <> '' THEN EXCLUDED.name
                                  ELSE beta_access_requests.name END,
            company        = CASE WHEN EXCLUDED.company <> '' THEN EXCLUDED.company
                                  ELSE beta_access_requests.company END,
            website        = CASE WHEN EXCLUDED.website <> '' THEN EXCLUDED.website
                                  ELSE beta_access_requests.website END,
            use_case       = CASE WHEN EXCLUDED.use_case <> '' THEN EXCLUDED.use_case
                                  ELSE beta_access_requests.use_case END,
            monthly_volume = CASE WHEN EXCLUDED.monthly_volume <> '' THEN EXCLUDED.monthly_volume
                                  ELSE beta_access_requests.monthly_volume END
        RETURNING *
        """,
        email.strip().lower(),
        name.strip(),
        company.strip(),
        website.strip(),
        use_case.strip(),
        monthly_volume.strip(),
    )
    return _row(row)


async def get_by_email(email: str) -> dict[str, Any] | None:
    row = await db.fetchrow(
        "SELECT * FROM beta_access_requests WHERE lower(email) = lower($1)", email.strip()
    )
    return _row(row) if row else None


async def list_requests(status: str | None = None) -> list[dict[str, Any]]:
    if status:
        rows = await db.fetch(
            "SELECT * FROM beta_access_requests WHERE status = $1 ORDER BY created_at", status
        )
    else:
        rows = await db.fetch("SELECT * FROM beta_access_requests ORDER BY created_at")
    return [_row(r) for r in rows]


async def pending_count() -> int:
    """How many requests nobody has looked at yet.

    A count, not `len(list_requests('pending'))`: this is read on every page load of the
    product for an operator, and the partial index on (created_at) WHERE status = 'pending'
    answers it without touching the rows.
    """
    return int(
        await db.fetchval("SELECT count(*) FROM beta_access_requests WHERE status = 'pending'") or 0
    )


async def invite(email: str) -> dict[str, Any]:
    """Approve a request and mint its invite code.

    Creates the row if the address never applied, so an operator can invite someone
    directly from a call without making them fill in the form first. Re-inviting a
    pending or declined address issues a fresh code; an already-redeemed one is left alone.
    """
    existing = await get_by_email(email)
    if existing and existing["status"] == "redeemed":
        raise Conflict(f"{email} has already redeemed an invite.")

    code = new_invite_code()
    async with db.transaction() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO beta_access_requests (email, status, invite_code, invited_at)
            VALUES ($1, 'invited', $2, now())
            ON CONFLICT (lower(email)) DO UPDATE SET
                status      = 'invited',
                invite_code = EXCLUDED.invite_code,
                invited_at  = now()
            RETURNING *
            """,
            email.strip().lower(),
            code,
        )
        # The code reaches the person by mail, from every door onto this function (the
        # console, the CLI, an agent) and in the same transaction as the row, so a minted
        # code is never one the applicant was not told about. The worker sends it.
        await queue.enqueue(
            INVITE_EMAIL_JOB,
            {"email": row["email"], "code": code},
            dedupe_key=f"{INVITE_EMAIL_JOB}:{code}",
            conn=conn,
        )
    return _row(row)


async def decline(email: str) -> dict[str, Any]:
    row = await db.fetchrow(
        """
        UPDATE beta_access_requests
        SET status = 'declined', invite_code = NULL
        WHERE lower(email) = lower($1) AND status <> 'redeemed'
        RETURNING *
        """,
        email.strip(),
    )
    if row is None:
        raise NotFound(f"No open request for {email}.")
    return _row(row)


async def redeem(code: str, user_id: str) -> dict[str, Any]:
    """Bind an invite to the signed-in user.

    Single statement so two tabs redeeming the same code at once cannot both succeed: the
    WHERE clause only matches an unredeemed row, and the second UPDATE finds nothing.
    A user who already holds access redeeming a second code is refused rather than
    silently burning someone else's invite.
    """
    normalized = code.strip().upper()
    if not normalized:
        raise NotFound("Enter an invite code.")

    if await has_access(user_id):
        raise Conflict("This account already has beta access.")

    row = await db.fetchrow(
        """
        UPDATE beta_access_requests
        SET status = 'redeemed', redeemed_by_user_id = $2, redeemed_at = now()
        WHERE invite_code = $1 AND status = 'invited'
        RETURNING *
        """,
        normalized,
        user_id,
    )
    if row is None:
        exists = await db.fetchval(
            "SELECT status FROM beta_access_requests WHERE invite_code = $1", normalized
        )
        if exists == "redeemed":
            raise Conflict("That invite code has already been used.")
        raise NotFound("That invite code is not valid.")
    return _row(row)


async def has_access(user_id: str) -> bool:
    """True when the user may create a workspace.

    Two ways in: they redeemed a code, or a teammate already added them to a workspace.
    The second matters so an invited founder can bring colleagues without each needing a
    code of their own.
    """
    return bool(
        await db.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM beta_access_requests WHERE redeemed_by_user_id = $1
            ) OR EXISTS (
                SELECT 1 FROM workspace_members WHERE user_id = $1
            )
            """,
            user_id,
        )
    )
