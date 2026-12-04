"""Turning sends that did not bounce into knowledge.

A self-rescheduling tick, like the send scheduler and the operator credit grant. Every
hour it asks `domains.confirm_deliveries` to look at outbound messages accepted more
than 72 hours ago that no bounce has come back for, record each address as delivered,
and add the address's name pattern to its domain's tally. That tally is what lets the
verifier vouch for the next person at a domain whose server accepts every address.

Each message is stamped once read, so the tick costs one indexed scan when there is
nothing to do, and a bounce that arrives later still wins: `record_outcome` overwrites a
delivered with a bounced, never the other way round.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog

from core import db
from core.queue import queue
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import domains

log = structlog.get_logger(__name__)

TICK = "deliveries.confirm"
TICK_INTERVAL_SECONDS = 3600


@handler(TICK)
async def deliveries_tick(job: Job) -> dict[str, object]:
    try:
        confirmed = await domains.confirm_deliveries()
    finally:
        # Reschedule even when the sweep raised: a transient DB error must not end the
        # loop, and the upkeep hook only revives it once nothing is pending.
        await _schedule_next_tick(TICK_INTERVAL_SECONDS)
    if confirmed:
        log.info("deliveries.confirmed", count=confirmed)
    return {"confirmed": confirmed}


async def _schedule_next_tick(delay_seconds: float) -> None:
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    bucket = int(due.timestamp() // 60)
    await queue.enqueue(TICK, {}, run_at=due, dedupe_key=f"{TICK}:{bucket}")


async def ensure_deliveries_scheduled() -> None:
    """Keep the loop alive across restarts and lost ticks."""
    pending = await db.fetchval(
        "SELECT count(*) FROM jobs WHERE kind = $1 AND status IN ('pending', 'running')", TICK
    )
    if int(pending or 0) == 0:
        await _schedule_next_tick(5)
