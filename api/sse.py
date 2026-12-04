"""Server-sent events for a call that has something to say while it works.

The architect runs up to eight model turns, most of a minute in which the app used to show
a spinner and nothing else. `progress_stream` runs the work as its own task and streams each
report as a `progress` event, then the finished body as a `result` event, over the same POST
the app already made. A caller that does not ask for `text/event-stream` never comes here.

Two properties the endpoint depends on:

- **A refusal before the first report is an ordinary HTTP error.** Ownership and the credit
  check run before the work reports anything, so a 404 or a 402 still comes back as JSON with
  its status through the domain error handler, and the app handles it like any refused call.
- **Closing the tab does not cancel the work.** The model calls are already paid for, and
  the conversation is written when the design finishes; a design the person walked away
  from is still in the chat history when they come back. The task is held in `_running` so
  nothing collects it mid-flight.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import structlog
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from core.errors import OutreachError

log = structlog.get_logger(__name__)

Report = Callable[[dict[str, Any]], Awaitable[None]]

# A comment line this often keeps an idle proxy from closing a stream whose model call is
# only slow.
HEARTBEAT_SECONDS = 15.0

_running: set[asyncio.Task[Any]] = set()


def _event(name: str, payload: Any) -> str:
    return f"event: {name}\ndata: {json.dumps(jsonable_encoder(payload))}\n\n"


def _error_payload(exc: BaseException | None) -> dict[str, Any]:
    """The same fields the domain error handler writes, plus the status it would have set."""
    if isinstance(exc, OutreachError):
        return {
            "error": type(exc).__name__,
            "message": exc.message,
            "status": exc.status_code,
            **exc.context,
        }
    return {"error": "Error", "message": "Something went wrong on our side.", "status": 500}


def _settle(task: asyncio.Task[Any]) -> None:
    _running.discard(task)
    if task.cancelled():
        return
    # Reading the exception marks it retrieved, so a task whose client left does not end
    # in "exception was never retrieved"; a domain error is an answer, not a fault.
    exc = task.exception()
    if exc is not None and not isinstance(exc, OutreachError):
        log.error("sse.work_failed", exc_info=exc)


async def _events(
    task: asyncio.Task[Any], queue: asyncio.Queue[dict[str, Any]], first: dict[str, Any] | None
) -> AsyncIterator[str]:
    if first is not None:
        yield _event("progress", first)
    while True:
        if task.done():
            while not queue.empty():
                yield _event("progress", queue.get_nowait())
            if not task.cancelled() and task.exception() is None:
                yield _event("result", task.result())
            else:
                yield _event(
                    "error", None if task.cancelled() else _error_payload(task.exception())
                )
            return

        getter = asyncio.ensure_future(queue.get())
        try:
            done, _ = await asyncio.wait(
                {getter, task}, timeout=HEARTBEAT_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            # The client left, or the work finished first: either way this getter is done
            # with, and a pending one would swallow the next report.
            if not getter.done():
                getter.cancel()
        if getter.done() and not getter.cancelled():
            yield _event("progress", getter.result())
        elif not done:
            yield ": keep-alive\n\n"


async def progress_stream(work: Callable[[Report], Awaitable[Any]]) -> StreamingResponse:
    """Run `work(report)` and stream what it reports, then what it returns."""
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    task = asyncio.ensure_future(work(queue.put))
    _running.add(task)
    task.add_done_callback(_settle)

    # Hold the response until the work has said something or finished, so a refusal before
    # it starts is still a status code rather than an event.
    first = asyncio.ensure_future(queue.get())
    await asyncio.wait({first, task}, return_when=asyncio.FIRST_COMPLETED)
    report: dict[str, Any] | None = None
    if first.done():
        report = first.result()
    else:
        first.cancel()
        refused = task.exception()
        if refused is not None:
            raise refused

    return StreamingResponse(
        _events(task, queue, report),
        media_type="text/event-stream",
        # nginx and some proxies buffer a response until it ends, which would turn the
        # stream back into one long wait.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
