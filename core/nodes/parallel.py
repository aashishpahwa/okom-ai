"""Working on several leads at once.

A node's per-lead work is almost entirely waiting: a search, a page fetch, a model call.
Done one lead at a time, a step's wall clock is the sum of every round trip -- eighty-seven
companies at six seconds each is nine minutes in which the worker is idle and the canvas
shows one card. The work per lead is independent (each writes its own lead row and nothing
else), so the only reason it was serial was the `for` loop.

Two properties the callers depend on:

* **Results come back in input order**, whatever order the work finished in. Discovery's
  top-N and the lead lists downstream read as the order the leads arrived.
* **A raised exception still fails the node**, and no work starts after one is raised.
  Handlers already catch `ProviderError` per lead and carry on; what escapes is fatal
  (`InsufficientCredits`, a paused budget guard, a `ValidationError` about the campaign),
  and those should stop the node rather than be swallowed into a partial result. In-flight
  leads are allowed to finish -- at most `limit` of them -- because cancelling a call we
  have already paid for loses the result without refunding it.

`budget_guard` is checked by some handlers before each paid operation. Under concurrency a
few leads can pass that check together and overshoot the ceiling by a batch, which is the
same overshoot the guard already tolerates between nodes: it is a ceiling that pauses a
runaway campaign, not an accountant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import TypeVar, cast

from core.config import get_settings

T = TypeVar("T")
Lead = TypeVar("Lead")


class _Abandoned(Exception):
    """Stands in for a lead never started, because another lead had already failed the node."""


def lead_concurrency(configured: int | None = None) -> int:
    """How many leads to work on at once, never below one."""
    limit = get_settings().node_lead_concurrency if configured is None else configured
    return max(1, limit)


async def map_leads(
    leads: Sequence[Lead],
    work: Callable[[Lead], Awaitable[T]],
    *,
    limit: int | None = None,
) -> list[T]:
    """Run `work` over `leads`, at most `limit` at a time, results in input order."""
    width = lead_concurrency(limit)
    if width == 1 or len(leads) <= 1:
        return [await work(lead) for lead in leads]

    gate = asyncio.Semaphore(width)
    stop = False

    async def one(lead: Lead) -> T:
        nonlocal stop
        async with gate:
            if stop:
                # Something already failed the node. Starting another paid call would
                # spend credits on a result nobody is going to read.
                raise _Abandoned
            try:
                return await work(lead)
            except BaseException:
                stop = True
                raise

    settled = await asyncio.gather(*(one(lead) for lead in leads), return_exceptions=True)
    for item in settled:
        # The failure itself, not the leads it abandoned, is what the worker should see.
        if isinstance(item, BaseException) and not isinstance(item, _Abandoned):
            raise item
    return cast("list[T]", settled)
