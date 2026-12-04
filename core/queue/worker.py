"""Worker loop: claim jobs, run their handlers, record the outcome.

Handlers register themselves by job kind. Node handlers (M3) will register here too, so
the worker never needs to know what a campaign node is — it only knows how to run a job
and how to fail one safely.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from core import db
from core.config import get_settings
from core.errors import OutreachError
from core.queue import queue
from core.queue.queue import Job

log = structlog.get_logger(__name__)

Handler = Callable[[Job], Awaitable[dict[str, Any] | None]]
registry: dict[str, Handler] = {}

# Coroutines run alongside the reaper. Used for self-healing loops that must exist but are
# not driven by a claimed job -- notably the send scheduler's tick.
upkeep_hooks: list[Callable[[], Awaitable[None]]] = []


def handler(kind: str) -> Callable[[Handler], Handler]:
    """Register a coroutine as the handler for a job kind."""

    def decorator(fn: Handler) -> Handler:
        if kind in registry:
            raise RuntimeError(f"Two handlers registered for job kind {kind!r}")
        registry[kind] = fn
        return fn

    return decorator


class Worker:
    def __init__(
        self,
        *,
        concurrency: int | None = None,
        poll_interval: float | None = None,
        claim_ttl: int | None = None,
        worker_id: str | None = None,
    ) -> None:
        settings = get_settings()
        self.concurrency = concurrency or settings.worker_concurrency
        self.poll_interval = poll_interval or settings.worker_poll_interval_seconds
        self.claim_ttl = claim_ttl or settings.worker_claim_ttl_seconds
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._stopping = asyncio.Event()
        self._running: set[asyncio.Task[None]] = set()

    def stop(self) -> None:
        self._stopping.set()

    async def run(self) -> None:
        log.info("worker.start", worker_id=self.worker_id, concurrency=self.concurrency)
        reaper = asyncio.create_task(self._reaper_loop())
        try:
            while not self._stopping.is_set():
                free = self.concurrency - len(self._running)
                if free <= 0:
                    await self._wait_for_capacity()
                    continue

                jobs = await queue.claim(self.worker_id, limit=free)
                if not jobs:
                    # Nothing due. Sleep, but wake immediately on shutdown.
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._stopping.wait(), self.poll_interval)
                    continue

                for job in jobs:
                    task = asyncio.create_task(self._run_job(job))
                    self._running.add(task)
                    task.add_done_callback(self._running.discard)
        finally:
            reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reaper
            # Let in-flight jobs finish rather than orphaning their rows in 'running'.
            if self._running:
                log.info("worker.draining", jobs=len(self._running))
                await asyncio.gather(*self._running, return_exceptions=True)
            await db.close_pool()
            log.info("worker.stopped", worker_id=self.worker_id)

    async def _wait_for_capacity(self) -> None:
        if self._running:
            await asyncio.wait(self._running, return_when=asyncio.FIRST_COMPLETED)
        else:
            await asyncio.sleep(self.poll_interval)

    async def _run_job(self, job: Job) -> None:
        bound = log.bind(job_id=job.id, kind=job.kind, attempt=job.attempts)
        fn = registry.get(job.kind)

        if fn is None:
            # An unknown kind means a deploy skew or a typo. Retrying cannot fix either.
            bound.error("worker.unknown_kind")
            await queue.fail(
                job.id, f"No handler registered for kind {job.kind!r}", retryable=False
            )
            return

        heartbeat = asyncio.create_task(self._heartbeat(job.id))
        try:
            result = await fn(job)
        except OutreachError as exc:
            bound.warning("worker.job_failed", error=str(exc), retryable=exc.retryable)
            status = await queue.fail(job.id, str(exc), retryable=exc.retryable)
            bound.info("worker.job_outcome", status=status)
        except asyncio.CancelledError:
            # Shutdown mid-job. Release the claim so another worker picks it up promptly
            # instead of waiting out the stall TTL.
            await queue.fail(job.id, "Worker shut down mid-job", retryable=True)
            raise
        except Exception as exc:  # noqa: BLE001 - the worker must survive any handler
            bound.exception("worker.job_error")
            status = await queue.fail(job.id, f"{type(exc).__name__}: {exc}", retryable=True)
            bound.info("worker.job_outcome", status=status)
        else:
            await queue.complete(job.id, result)
            bound.info("worker.job_done")
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _heartbeat(self, job_id: str) -> None:
        """Keep a long job's claim fresh for as long as this worker is actually running it.

        Renews at a third of the TTL so two consecutive failures still leave room before the
        reaper acts. If the row stops accepting renewals the job was reclaimed by someone
        else, and this worker should stop pretending to hold it.
        """
        interval = max(5.0, self.claim_ttl / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                if not await queue.renew(job_id, self.worker_id):
                    log.warning("worker.heartbeat_lost", job_id=job_id)
                    return
            except Exception:  # noqa: BLE001 - a failed renewal must never kill the job
                log.exception("worker.heartbeat_error", job_id=job_id)

    async def _reaper_loop(self) -> None:
        """Periodically return jobs stranded by crashed workers, and run upkeep hooks."""
        while not self._stopping.is_set():
            try:
                reclaimed = await queue.reclaim_stalled(self.claim_ttl)
                if reclaimed:
                    log.warning("worker.reclaimed_stalled", count=reclaimed)
                for hook in upkeep_hooks:
                    await hook()
            except Exception:  # noqa: BLE001 - never let the reaper kill the worker
                log.exception("worker.reaper_error")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self.claim_ttl / 2)


def install_signal_handlers(worker: Worker) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, worker.stop)
