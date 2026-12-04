"""Queue behaviour under concurrency and failure.

The claim path is the load-bearing part of the campaign engine: if two workers can ever
claim the same job, a campaign sends duplicate emails to real people. That is the failure
this file exists to rule out.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]


async def test_enqueue_and_claim(clean_db: None, workspace: dict) -> None:
    from core.queue import queue

    job_id = await queue.enqueue("test.noop", {"n": 1}, workspace_id=workspace["id"])
    assert job_id

    claimed = await queue.claim("worker-a", limit=10)
    assert len(claimed) == 1
    assert claimed[0].id == job_id
    assert claimed[0].payload == {"n": 1}
    assert claimed[0].attempts == 1


async def test_future_jobs_are_not_claimed(clean_db: None, workspace: dict) -> None:
    """A follow-up scheduled for next Tuesday must stay invisible until next Tuesday."""
    from core.queue import queue

    await queue.enqueue("test.later", {}, workspace_id=workspace["id"], delay_seconds=3600)
    assert await queue.claim("worker-a", limit=10) == []

    # Move it into the past and it becomes claimable, with no other change.
    from core import db

    await db.execute("UPDATE jobs SET run_at = now() - interval '1 second'")
    assert len(await queue.claim("worker-a", limit=10)) == 1


async def test_concurrent_workers_never_double_claim(clean_db: None, workspace: dict) -> None:
    """The property that matters: 50 jobs, 10 workers, every job claimed exactly once."""
    from core.queue import queue

    for i in range(50):
        await queue.enqueue("test.race", {"i": i}, workspace_id=workspace["id"])

    results = await asyncio.gather(*(queue.claim(f"worker-{n}", limit=10) for n in range(10)))

    claimed_ids = [job.id for batch in results for job in batch]
    assert len(claimed_ids) == 50, "every job should be claimed"
    assert len(set(claimed_ids)) == 50, "no job may be claimed by two workers"


async def test_priority_ordering(clean_db: None, workspace: dict) -> None:
    from core.queue import queue

    await queue.enqueue("test.low", {"p": "low"}, workspace_id=workspace["id"], priority=0)
    await queue.enqueue("test.high", {"p": "high"}, workspace_id=workspace["id"], priority=10)

    first = await queue.claim("worker-a", limit=1)
    assert first[0].payload["p"] == "high"


async def test_dedupe_key_collapses_duplicates(clean_db: None, workspace: dict) -> None:
    from core.queue import queue

    first = await queue.enqueue(
        "test.dedupe", {}, workspace_id=workspace["id"], dedupe_key="brand-research:ws1"
    )
    second = await queue.enqueue(
        "test.dedupe", {}, workspace_id=workspace["id"], dedupe_key="brand-research:ws1"
    )

    assert first is not None
    assert second is None, "a duplicate enqueue should be swallowed, not queued twice"
    assert len(await queue.claim("worker-a", limit=10)) == 1


async def test_retry_uses_backoff_then_dies(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.queue import queue

    job_id = await queue.enqueue("test.flaky", {}, workspace_id=workspace["id"], max_attempts=2)

    await queue.claim("worker-a", limit=1)
    status = await queue.fail(job_id, "boom", retryable=True)
    assert status == "pending"

    row = await db.fetchrow("SELECT run_at, attempts, last_error FROM jobs WHERE id = $1", job_id)
    assert row["attempts"] == 1
    assert row["last_error"] == "boom"
    assert row["run_at"] > datetime.now(UTC), "retry must be scheduled in the future"

    # Second failure exhausts max_attempts.
    await db.execute("UPDATE jobs SET run_at = now() - interval '1 second' WHERE id = $1", job_id)
    await queue.claim("worker-a", limit=1)
    assert await queue.fail(job_id, "boom again", retryable=True) == "dead"


async def test_non_retryable_failure_skips_retries(clean_db: None, workspace: dict) -> None:
    """Insufficient credits should not be retried five times to fail identically."""
    from core.queue import queue

    job_id = await queue.enqueue("test.broke", {}, workspace_id=workspace["id"], max_attempts=5)
    await queue.claim("worker-a", limit=1)

    assert await queue.fail(job_id, "no credits", retryable=False) == "dead"
    assert await queue.claim("worker-a", limit=10) == []


async def test_reaper_returns_stalled_jobs(clean_db: None, workspace: dict) -> None:
    """A worker killed mid-job must not strand that work forever."""
    from core import db
    from core.queue import queue

    job_id = await queue.enqueue("test.stall", {}, workspace_id=workspace["id"])
    await queue.claim("worker-doomed", limit=1)

    # Simulate the worker dying: the lock is left behind and goes stale.
    await db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id = $1", job_id
    )

    assert await queue.reclaim_stalled(ttl_seconds=300) == 1
    reclaimed = await queue.claim("worker-healthy", limit=1)
    assert len(reclaimed) == 1
    assert reclaimed[0].id == job_id


async def test_reaper_kills_jobs_past_max_attempts(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.queue import queue

    job_id = await queue.enqueue("test.stall", {}, workspace_id=workspace["id"], max_attempts=1)
    await queue.claim("worker-doomed", limit=1)
    await db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id = $1", job_id
    )

    await queue.reclaim_stalled(ttl_seconds=300)
    status = await db.fetchval("SELECT status FROM jobs WHERE id = $1", job_id)
    assert status == "dead", "a stalled job that is out of attempts should not loop forever"


async def test_dead_letters_are_listable(clean_db: None, workspace: dict) -> None:
    from core.queue import queue

    job_id = await queue.enqueue("test.dead", {}, workspace_id=workspace["id"])
    await queue.claim("worker-a", limit=1)
    await queue.fail(job_id, "fatal", retryable=False)

    dead = await queue.dead_letter(workspace_id=workspace["id"])
    assert len(dead) == 1
    assert dead[0]["last_error"] == "fatal"


async def test_enqueue_inside_caller_transaction_rolls_back(
    clean_db: None, workspace: dict
) -> None:
    """A node handler that fails after enqueueing downstream work must not leave it queued."""
    from core import db
    from core.queue import queue

    with pytest.raises(RuntimeError):
        async with db.transaction() as conn:
            await queue.enqueue("test.txn", {}, workspace_id=workspace["id"], conn=conn)
            raise RuntimeError("handler blew up after enqueueing")

    assert await db.fetchval("SELECT count(*) FROM jobs") == 0


async def test_completed_job_records_result(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.queue import queue

    job_id = await queue.enqueue("test.done", {}, workspace_id=workspace["id"])
    await queue.claim("worker-a", limit=1)
    await queue.complete(job_id, {"leads_out": 12})

    row = await db.fetchrow("SELECT status, result, completed_at FROM jobs WHERE id = $1", job_id)
    assert row["status"] == "completed"
    assert row["result"] == {"leads_out": 12}
    assert row["completed_at"] is not None


async def test_run_at_accepts_explicit_datetime(clean_db: None, workspace: dict) -> None:
    """Sequence steps schedule by absolute time, not relative delay."""
    from core import db
    from core.queue import queue

    when = datetime.now(UTC) + timedelta(days=7)
    job_id = await queue.enqueue(
        "test.sequence_step", {}, workspace_id=workspace["id"], run_at=when
    )

    stored = await db.fetchval("SELECT run_at FROM jobs WHERE id = $1", job_id)
    assert abs((stored - when).total_seconds()) < 1


async def test_renew_keeps_a_long_job_from_being_reclaimed(clean_db: None, workspace: dict) -> None:
    """A slow job is not a stalled one.

    The reaper judges liveness by the age of `locked_at`, which assumes every job finishes
    inside the claim TTL. A research node over a few dozen leads runs for many minutes, so
    without renewal it is reclaimed mid-flight, restarted from scratch, and eventually
    burns through max_attempts having never actually failed.
    """
    from core import db
    from core.queue import queue

    await queue.enqueue("campaign.node", {"node": "research"}, workspace_id=workspace["id"])
    claimed = await queue.claim("worker-slow", limit=1)
    assert len(claimed) == 1
    job = claimed[0]

    # Age the lock well past the TTL, as a long-running handler would.
    await db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id = $1", job.id
    )

    assert await queue.renew(job.id, "worker-slow") is True
    assert await queue.reclaim_stalled(300) == 0

    row = await db.fetchrow("SELECT status, attempts FROM jobs WHERE id = $1", job.id)
    assert row["status"] == "running"
    assert row["attempts"] == 1


async def test_renew_refuses_a_job_this_worker_no_longer_holds(
    clean_db: None, workspace: dict
) -> None:
    """After a genuine reclaim the old worker must not steal its claim back."""
    from core import db
    from core.queue import queue

    await queue.enqueue("campaign.node", {}, workspace_id=workspace["id"])
    job = (await queue.claim("worker-dead", limit=1))[0]

    await db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id = $1", job.id
    )
    assert await queue.reclaim_stalled(300) == 1

    assert await queue.renew(job.id, "worker-dead") is False


async def test_a_dead_worker_is_still_reclaimed(clean_db: None, workspace: dict) -> None:
    """The heartbeat must not defeat the reaper's actual purpose."""
    from core import db
    from core.queue import queue

    await queue.enqueue("campaign.node", {}, workspace_id=workspace["id"])
    job = (await queue.claim("worker-crashed", limit=1))[0]

    # No renewal: the worker died holding the claim.
    await db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id = $1", job.id
    )

    assert await queue.reclaim_stalled(300) == 1
    row = await db.fetchrow("SELECT status FROM jobs WHERE id = $1", job.id)
    assert row["status"] == "pending"
