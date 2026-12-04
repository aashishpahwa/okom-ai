"""The credit allowance that comes with the operator flag.

An operator (`app_users.is_admin`, granted by `ADMIN_EMAILS` on sign-in or by
`scripts/admin.py grant`) is one of us, running real campaigns to test the product, and
should never be stopped by the balance. So every workspace an operator *owns* receives
`ADMIN_DAILY_CREDITS` once per UTC day. Ownership rather than membership is deliberate: an
operator invited into a customer's workspace to help out must not turn that customer's
balance into a free one.
"""

from __future__ import annotations

from typing import Any

import asyncpg

from core import db
from core.billing import credits
from core.config import get_settings
from core.queue import queue

GRANT_REASON = "admin_daily"

# The worker's hourly tick (worker/handlers/admin_credits.py). Named here so the API can
# ask for a run without importing the worker package.
DAILY_TICK = "credits.admin_daily"

# "Today" is a UTC calendar day, so the allowance lands at the same instant for everyone
# and a workspace timezone change cannot double it.
_GRANTED_TODAY = f"""
    SELECT 1 FROM credit_ledger
    WHERE workspace_id = $1 AND reason = '{GRANT_REASON}'
      AND (created_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date
"""


async def grant_daily_credits(amount: int | None = None) -> list[dict[str, Any]]:
    """Give every operator-owned workspace today's allowance, if it has not had it yet.

    Idempotent by construction: the candidate query excludes workspaces that already have
    an `admin_daily` ledger row dated today (UTC), and each grant re-checks that under the
    workspace's row lock, so two ticks landing in the same second still write one grant.
    Returns one dict per grant actually made.
    """
    grant = get_settings().admin_daily_credits if amount is None else amount
    if grant <= 0:
        return []

    candidates = await db.fetch(
        f"""
        SELECT w.id AS workspace_id, min(u.id::text) AS user_id, min(u.email) AS email
        FROM workspaces w
        JOIN workspace_members m ON m.workspace_id = w.id AND m.role = 'owner'
        JOIN app_users u ON u.id = m.user_id AND u.is_admin
        WHERE NOT EXISTS (
            SELECT 1 FROM credit_ledger l
            WHERE l.workspace_id = w.id
              AND l.reason = '{GRANT_REASON}'
              AND (l.created_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date
        )
        GROUP BY w.id
        ORDER BY w.id
        """  # noqa: S608 - GRANT_REASON is a module constant, not input
    )

    granted: list[dict[str, Any]] = []
    for row in candidates:
        workspace_id = str(row["workspace_id"])
        async with db.transaction() as conn:
            await conn.execute("SELECT 1 FROM workspaces WHERE id = $1 FOR UPDATE", workspace_id)
            if await conn.fetchval(_GRANTED_TODAY, workspace_id):
                continue
            day = await conn.fetchval("SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD')")
            balance = await credits.grant(
                workspace_id,
                grant,
                reason=GRANT_REASON,
                ref_type="admin",
                ref_id=row["user_id"],
                metadata={"day": day, "email": row["email"]},
                conn=conn,
            )
        granted.append(
            {
                "workspace_id": workspace_id,
                "user_id": row["user_id"],
                "email": row["email"],
                "credits": grant,
                "balance": balance,
            }
        )
    return granted


async def request_grant_now(conn: asyncpg.Connection | None = None) -> None:
    """Ask the worker to run the daily grant now rather than at its next hourly tick.

    Called when the operator flag has just been set. Without it a new operator waits up to
    an hour for a balance that the product says they have, and the first thing they see is
    "running low". The tick is idempotent per workspace per day, so an extra run only ever
    grants what today has not yet granted. Deduped per minute so a burst of sign-ins is
    one job.
    """
    from datetime import UTC, datetime

    bucket = int(datetime.now(UTC).timestamp() // 60)
    await queue.enqueue(DAILY_TICK, {}, dedupe_key=f"{DAILY_TICK}:now:{bucket}", conn=conn)
