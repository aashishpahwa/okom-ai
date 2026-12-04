"""The durable job queue.

Campaigns run here rather than inside an agent runtime, because a campaign is mostly
*waiting* — three days until follow-up two, a week until the last touch. Representing that
as a row with a future `run_at` costs nothing and survives deploys, restarts and crashes.

Jobs are claimed with SELECT ... FOR UPDATE SKIP LOCKED, which is what lets N workers drain
one queue concurrently without ever handing the same job to two of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from core import db

# Retry backoff, in seconds, indexed by attempt number. Deliberately explicit rather than
# computed: it is easier to reason about "how long until attempt 4" when you can read it.
BACKOFF_SECONDS = [30, 120, 600, 3600, 21600]


@dataclass(slots=True)
class Job:
    id: str
    workspace_id: str | None
    kind: str
    payload: dict[str, Any]
    status: str
    attempts: int
    max_attempts: int
    run_at: datetime

    @classmethod
    def from_record(cls, record: asyncpg.Record) -> Job:
        return cls(
            id=str(record["id"]),
            workspace_id=str(record["workspace_id"]) if record["workspace_id"] else None,
            kind=record["kind"],
            payload=record["payload"] or {},
            status=record["status"],
            attempts=record["attempts"],
            max_attempts=record["max_attempts"],
            run_at=record["run_at"],
        )


async def enqueue(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    workspace_id: str | None = None,
    run_at: datetime | None = None,
    delay_seconds: float = 0,
    priority: int = 0,
    max_attempts: int = 5,
    dedupe_key: str | None = None,
    conn: asyncpg.Connection | None = None,
) -> str | None:
    """Add a job. Returns its id, or None when `dedupe_key` matched an in-flight job.

    Pass `conn` to enqueue inside a caller's transaction — the usual case when a node
    handler writes results and schedules downstream work, which must land atomically.
    """
    when = run_at or datetime.now(UTC) + timedelta(seconds=delay_seconds)

    sql = """
        INSERT INTO jobs (workspace_id, kind, payload, run_at, priority, max_attempts, dedupe_key)
        VALUES ($1, $2, $3::jsonb, $4, $5, $6, $7)
        ON CONFLICT DO NOTHING
        RETURNING id
    """
    args = (
        workspace_id,
        kind,
        payload or {},
        when,
        priority,
        max_attempts,
        dedupe_key,
    )

    if conn is not None:
        row = await conn.fetchrow(sql, *args)
    else:
        row = await db.fetchrow(sql, *args)

    return str(row["id"]) if row else None


async def claim(worker_id: str, limit: int = 1) -> list[Job]:
    """Atomically take up to `limit` due jobs for this worker.

    The inner SELECT ... FOR UPDATE SKIP LOCKED is the whole trick: rows another worker has
    already locked are skipped rather than waited on, so workers never serialise behind each
    other and no job is ever claimed twice.
    """
    sql = """
        UPDATE jobs
        SET status    = 'running',
            locked_by = $1,
            locked_at = now(),
            attempts  = attempts + 1
        WHERE id IN (
            SELECT id FROM jobs
            WHERE status = 'pending' AND run_at <= now()
            ORDER BY priority DESC, run_at
            FOR UPDATE SKIP LOCKED
            LIMIT $2
        )
        RETURNING *
    """
    records = await db.fetch(sql, worker_id, limit)
    return [Job.from_record(r) for r in records]


async def complete(job_id: str, result: dict[str, Any] | None = None) -> None:
    await db.execute(
        """
        UPDATE jobs
        SET status = 'completed', completed_at = now(), locked_by = NULL,
            locked_at = NULL, result = $2::jsonb, last_error = ''
        WHERE id = $1
        """,
        job_id,
        result or {},
    )


async def fail(job_id: str, error: str, *, retryable: bool = True) -> str:
    """Record a failure and decide what happens next.

    Returns the resulting status so the caller can log it. A non-retryable failure (bad
    config, insufficient credits) goes straight to 'dead' — retrying it would burn queue
    capacity to fail identically every time.
    """
    if not retryable:
        await db.execute(
            """
            UPDATE jobs
            SET status = 'dead', locked_by = NULL, locked_at = NULL,
                last_error = $2, completed_at = now()
            WHERE id = $1
            """,
            job_id,
            error[:4000],
        )
        return "dead"

    row = await db.fetchrow(
        """
        UPDATE jobs
        SET status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'pending' END,
            run_at = now() + make_interval(secs => $3),
            locked_by = NULL,
            locked_at = NULL,
            last_error = $2,
            completed_at = CASE WHEN attempts >= max_attempts THEN now() ELSE NULL END
        WHERE id = $1
        RETURNING status
        """,
        job_id,
        error[:4000],
        await _backoff_for(job_id),
    )
    return row["status"] if row else "unknown"


async def _backoff_for(job_id: str) -> float:
    attempts = await db.fetchval("SELECT attempts FROM jobs WHERE id = $1", job_id)
    if attempts is None:
        return BACKOFF_SECONDS[0]
    index = min(max(int(attempts) - 1, 0), len(BACKOFF_SECONDS) - 1)
    return float(BACKOFF_SECONDS[index])


async def dead_letter(workspace_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """Jobs that exhausted their retries. Surfaced in the run monitor, not silently dropped."""
    if workspace_id:
        rows = await db.fetch(
            """
            SELECT id, kind, payload, attempts, last_error, updated_at
            FROM jobs WHERE status = 'dead' AND workspace_id = $1
            ORDER BY updated_at DESC LIMIT $2
            """,
            workspace_id,
            limit,
        )
    else:
        rows = await db.fetch(
            """
            SELECT id, kind, payload, attempts, last_error, updated_at
            FROM jobs WHERE status = 'dead'
            ORDER BY updated_at DESC LIMIT $1
            """,
            limit,
        )
    return db.to_dicts(rows)


async def renew(job_id: str, worker_id: str) -> bool:
    """Push a running job's lock forward while its worker is still on it.

    The reaper decides a worker is dead by how old `locked_at` is, which silently assumes
    every job finishes well inside the claim TTL. A research node over a few dozen leads
    does not: it runs for many minutes, gets reclaimed mid-flight as "stalled", restarts
    from the beginning, re-spends the credits, and eventually exhausts max_attempts without
    ever having failed. Renewing while the handler works is what makes the TTL mean "this
    worker stopped reporting" rather than "this job took a while".

    Scoped to the holding worker so a job reclaimed in the meantime is not stolen back.
    """
    updated = await db.fetchval(
        """
        UPDATE jobs
           SET locked_at = now(), updated_at = now()
         WHERE id = $1 AND locked_by = $2 AND status = 'running'
        RETURNING 1
        """,
        job_id,
        worker_id,
    )
    return updated is not None


async def reclaim_stalled(ttl_seconds: int = 300) -> int:
    """Return jobs abandoned by dead workers to the queue. See the SQL function's comment."""
    return await db.fetchval("SELECT reclaim_stalled_jobs($1)", ttl_seconds) or 0
