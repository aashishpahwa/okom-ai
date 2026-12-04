"""Working several leads at once, without changing what a node produces.

No database and no network: these are properties of `map_leads` itself, and they are the
properties every converted handler leans on -- input order, a bounded width, and a failure
that still fails the node.
"""

from __future__ import annotations

import asyncio

import pytest

from core.errors import ProviderError
from core.nodes.parallel import map_leads


async def test_results_come_back_in_input_order_not_completion_order():
    """The lead that finishes last is still the last row of the result."""

    async def work(delay: int) -> int:
        await asyncio.sleep(delay / 1000)
        return delay

    # Descending delays: completion order is the exact reverse of input order.
    assert await map_leads([40, 30, 20, 10], work, limit=4) == [40, 30, 20, 10]


async def test_never_more_than_the_limit_are_in_flight():
    live = 0
    high_water = 0

    async def work(n: int) -> int:
        nonlocal live, high_water
        live += 1
        high_water = max(high_water, live)
        await asyncio.sleep(0.01)
        live -= 1
        return n

    await map_leads(list(range(20)), work, limit=4)
    assert high_water == 4


async def test_a_width_of_one_is_the_old_sequential_behaviour():
    order: list[int] = []

    async def work(n: int) -> int:
        order.append(n)
        await asyncio.sleep(0.01 if n == 0 else 0)
        return n

    await map_leads([0, 1, 2], work, limit=1)
    assert order == [0, 1, 2]


async def test_a_failure_fails_the_node_and_stops_further_work():
    """What escapes a handler's own `except ProviderError` is fatal -- out of credits, a
    paused budget guard. It has to reach the worker, and nothing else should be bought."""
    started: list[int] = []

    async def work(n: int) -> int:
        started.append(n)
        await asyncio.sleep(0.01)
        if n == 0:
            raise ProviderError("tavily", "out of credits")
        return n

    with pytest.raises(ProviderError):
        await map_leads(list(range(50)), work, limit=2)

    # The two in flight when it failed, and nothing after them.
    assert len(started) <= 2


async def test_the_first_failure_is_the_one_reported():
    async def work(n: int) -> int:
        raise ProviderError("tavily", f"failure {n}")

    with pytest.raises(ProviderError) as raised:
        await map_leads([0], work, limit=4)
    assert "failure 0" in str(raised.value)


async def test_an_empty_batch_does_nothing():
    async def work(n: int) -> int:  # pragma: no cover - must never be called
        raise AssertionError("called with no leads")

    assert await map_leads([], work, limit=4) == []
