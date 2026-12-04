"""Daily credit allowance for operators.

A self-rescheduling tick, like the send scheduler and the inbox sync. Every hour it asks
`admins.grant_daily_credits` to top up each operator-owned workspace that has not had
today's grant yet; the repository is what makes that idempotent, so running the tick more
often than daily costs one indexed query and changes nothing. Hourly rather than daily so
a worker that was down at midnight catches up within the hour instead of skipping a day.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog

from core import db
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import admins

log = structlog.get_logger(__name__)

TICK = admins.DAILY_TICK
TICK_INTERVAL_SECONDS = 3600


@handler(TICK)
async def admin_credits_tick(job: Job) -> dict[str, object]:
    try:
        granted = await admins.grant_daily_credits()
    finally:
        # Reschedule even when the grant raised: a transient DB error must not end the
        # loop, and the upkeep hook only revives it once nothing is pending.
        await _schedule_next_tick(TICK_INTERVAL_SECONDS)
    for g in granted:
        log.info(
            "admin.daily_credits_granted",
            workspace_id=g["workspace_id"],
            email=g["email"],
            credits=g["credits"],
            balance=g["balance"],
        )
    return {"granted": len(granted)}


async def _schedule_next_tick(delay_seconds: float) -> None:
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    bucket = int(due.timestamp() // 60)
    await queue.enqueue(TICK, {}, run_at=due, dedupe_key=f"{TICK}:{bucket}")


async def ensure_admin_credits_scheduled() -> None:
    """Keep the loop alive across restarts and lost ticks."""
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')", TICK
    )
    if int(pending or 0) == 0:
        await _schedule_next_tick(5)
