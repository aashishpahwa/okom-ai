"""The progress stream behind the architect chat, checked without a database or a server.

What the endpoint depends on: reports arrive in order and the result last, a refusal before
the first report is still an HTTP error, and a client that leaves does not cancel the work.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest

from api import sse
from api.sse import Report, progress_stream
from core.errors import InsufficientCredits, ValidationError


def _parse(body: str) -> list[tuple[str, Any]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.split("\n") if not line.startswith(":"))
        if lines:
            events.append((lines["event"], json.loads(lines["data"])))
    return events


async def _body(response: Any) -> str:
    return "".join([chunk async for chunk in response.body_iterator])


async def test_streams_each_report_then_the_result() -> None:
    async def work(report: Report) -> dict[str, Any]:
        await report({"stage": "thinking", "message": "Reading your brief"})
        await report({"stage": "looked", "message": "Looked over the 24 kinds of step it can use"})
        return {"reply": "Here it is.", "blueprint_id": uuid.UUID(int=1)}

    response = await progress_stream(work)

    assert response.media_type == "text/event-stream"
    assert response.headers["x-accel-buffering"] == "no"
    assert _parse(await _body(response)) == [
        ("progress", {"stage": "thinking", "message": "Reading your brief"}),
        ("progress", {"stage": "looked", "message": "Looked over the 24 kinds of step it can use"}),
        # Encoded the way FastAPI would have encoded the JSON body.
        ("result", {"reply": "Here it is.", "blueprint_id": str(uuid.UUID(int=1))}),
    ]


async def test_a_refusal_before_the_first_report_is_raised_not_streamed() -> None:
    async def work(report: Report) -> dict[str, Any]:
        raise InsufficientCredits("ws-1", required=30, balance=0)

    with pytest.raises(InsufficientCredits):
        await progress_stream(work)


async def test_a_failure_after_it_started_is_an_error_event() -> None:
    async def work(report: Report) -> dict[str, Any]:
        await report({"stage": "thinking", "message": "Reading your brief"})
        raise ValidationError("That brief names no one to contact.")

    events = _parse(await _body(await progress_stream(work)))

    assert events[-1] == (
        "error",
        {
            "error": "ValidationError",
            "message": "That brief names no one to contact.",
            "status": 422,
        },
    )


async def test_a_quiet_stretch_sends_a_keep_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "HEARTBEAT_SECONDS", 0.01)

    async def work(report: Report) -> dict[str, Any]:
        await report({"stage": "thinking", "message": "Sketching the flow"})
        await asyncio.sleep(0.05)
        return {"reply": "done"}

    body = await _body(await progress_stream(work))

    assert ": keep-alive" in body
    assert _parse(body)[-1] == ("result", {"reply": "done"})


async def test_the_work_carries_on_after_the_client_leaves() -> None:
    release = asyncio.Event()
    finished = asyncio.Event()

    async def work(report: Report) -> dict[str, Any]:
        await report({"stage": "thinking", "message": "Reading your brief"})
        await release.wait()
        finished.set()
        return {"reply": "saved"}

    response = await progress_stream(work)
    stream = response.body_iterator
    await stream.__anext__()
    await stream.aclose()  # the tab closed

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
