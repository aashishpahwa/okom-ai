"""Worker entrypoint: `python -m worker`."""

from __future__ import annotations

import asyncio
import logging

import structlog

# Importing the handler modules is what registers them. Without this the registry is empty
# and every claimed job dead-letters as "no handler".
import worker.handlers  # noqa: F401
from core.queue.worker import Worker, install_signal_handlers, upkeep_hooks
from worker.handlers.admin_credits import ensure_admin_credits_scheduled
from worker.handlers.deliveries import ensure_deliveries_scheduled
from worker.handlers.directory import ensure_directory_scheduled
from worker.handlers.inbox_sync import ensure_sync_scheduled
from worker.handlers.replies import ensure_replies_queued
from worker.handlers.sending import ensure_tick_scheduled


def configure_logging() -> None:
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ]
    )


async def main() -> None:
    configure_logging()

    # The send scheduler is a self-rescheduling tick. Seed it now, and register it as an
    # upkeep hook so the reaper revives the loop if a tick is ever lost.
    await ensure_tick_scheduled()
    upkeep_hooks.append(ensure_tick_scheduled)
    # Inbound mail written by any path that did not queue its own classification is
    # picked up here, so a reply never sits unlabeled because of how it arrived.
    await ensure_replies_queued()
    upkeep_hooks.append(ensure_replies_queued)
    # Replies are read from connected mailboxes on their own tick, every two minutes.
    await ensure_sync_scheduled()
    upkeep_hooks.append(ensure_sync_scheduled)
    # Operators get their daily credit allowance from an hourly tick; the repository keeps
    # it to one grant per workspace per UTC day however often the tick runs.
    await ensure_admin_credits_scheduled()
    upkeep_hooks.append(ensure_admin_credits_scheduled)
    # Sends that stay unbounced for 72 hours become delivered outcomes on an hourly tick,
    # which is what teaches the verifier a domain's address pattern.
    await ensure_deliveries_scheduled()
    upkeep_hooks.append(ensure_deliveries_scheduled)
    # The decision-maker directory builds itself on a five-minute tick: queued companies
    # get their leaders found, targets get more companies, old addresses get re-checked.
    await ensure_directory_scheduled()
    upkeep_hooks.append(ensure_directory_scheduled)

    worker = Worker()
    install_signal_handlers(worker)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
