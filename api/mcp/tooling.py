"""What every tool goes through: the caller, the scope, the audit row, the error text.

`okom_tool` wraps a plain async function into a registered MCP tool. The function keeps
its own signature (the SDK reads it through `__wrapped__` to build the input schema), and
the wrapper adds what no tool should have to remember:

- resolve the caller and refuse a missing scope before any work happens;
- write one `agent_actions` row whether the call succeeded or failed;
- turn a domain error into a tool error a model can act on, and hide everything else.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, ParamSpec, TypeVar

import pydantic_core
import structlog
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from api.deps import WorkspaceContext
from api.mcp.auth import Actor, current_actor, require_scope, resolve_workspace
from api.mcp.registry import mcp
from core.config import get_settings
from core.errors import (
    BudgetExceeded,
    Forbidden,
    InsufficientCredits,
    OutreachError,
    Unauthorized,
)
from core.repositories import agent_access

log = structlog.get_logger()

P = ParamSpec("P")
R = TypeVar("R")

# The workspace a tool resolved, read back by the wrapper for the audit row.
_current_workspace: ContextVar[str | None] = ContextVar("okom_tool_workspace", default=None)

GENERIC_ERROR = (
    "Something went wrong on Okom's side. Try again in a moment; if it keeps happening, "
    "tell hello@okom.ai."
)


async def workspace_for(actor: Actor, workspace_id: str | None) -> WorkspaceContext:
    """`resolve_workspace`, remembering the answer for the audit row."""
    ctx = await resolve_workspace(actor, workspace_id)
    _current_workspace.set(ctx.workspace_id)
    return ctx


def explain(exc: OutreachError, actor: Actor | None) -> str:
    """A domain error as a sentence with a next step, for the model to read."""
    settings = get_settings()
    if isinstance(exc, InsufficientCredits):
        workspace = str(exc.context.get("workspace_id") or _current_workspace.get() or "")
        where = f"{settings.web_url}/w/{workspace}/settings?tab=billing" if workspace else ""
        return (
            f"Not enough credits: this needs {exc.context.get('required')} and the workspace "
            f"has {exc.context.get('balance')}. Top up at {where}".rstrip()
            + "."
        )
    if isinstance(exc, BudgetExceeded):
        return f"{exc.message} Raise the cap with okom_update_campaign, or leave it."
    if isinstance(exc, Forbidden) and "scope" not in exc.context:
        return f"{exc.message} Call okom_whoami to see the workspaces you belong to."
    if isinstance(exc, Unauthorized):
        return "Not signed in. Reconnect Okom from Settings › Connections."
    return exc.message


def jsonable(value: Any) -> Any:
    """Rows carry datetimes and UUIDs; the wire wants strings."""
    return pydantic_core.to_jsonable_python(value)


def page(items: list[Any], *, total: int, limit: int, offset: int) -> dict[str, Any]:
    count = len(items)
    has_more = offset + count < total
    return {
        "items": items,
        "count": count,
        "total": total,
        "offset": offset,
        "has_more": has_more,
        "next_offset": offset + count if has_more else None,
    }


def _credits_in(result: Any) -> int:
    if isinstance(result, dict):
        for key in ("credits_spent", "credits"):
            value = result.get(key)
            if isinstance(value, int | float):
                return int(value)
    return 0


def okom_tool(
    scope: str,
    *,
    title: str | None = None,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Register `fn` as an MCP tool that needs `scope`. Its docstring is the description."""

    annotations = ToolAnnotations(
        title=title,
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )

    def decorate(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        name = fn.__name__

        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            token = _current_workspace.set(None)
            started = time.monotonic()
            actor: Actor | None = None
            result: Any = None
            ok = False
            error = ""
            try:
                try:
                    actor = current_actor()
                    require_scope(actor, scope)
                    result = await fn(*args, **kwargs)
                    ok = True
                    return jsonable(result)
                except ToolError as exc:
                    error = str(exc)
                    raise
                except OutreachError as exc:
                    error = f"{type(exc).__name__}: {exc.message}"
                    raise ToolError(explain(exc, actor)) from None
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    log.exception("mcp.tool_failed", tool=name)
                    raise ToolError(GENERIC_ERROR) from None
            finally:
                workspace_id = _current_workspace.get()
                _current_workspace.reset(token)
                if actor is not None:
                    args_for_log = {
                        key: value
                        for key, value in kwargs.items()
                        if key != "ctx" and type(value).__name__ != "Context"
                    }
                    try:
                        await agent_access.record_action(
                            user_id=actor.user.id,
                            credential=actor.credential,
                            client_name=actor.client_name,
                            tool=name,
                            args=args_for_log,
                            workspace_id=workspace_id,
                            ok=ok,
                            error=error,
                            credits_spent=_credits_in(result),
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )
                    except Exception:  # noqa: BLE001 - the audit row must not mask the result
                        log.exception("mcp.audit_failed", tool=name)

        mcp.tool(name=name, title=title, annotations=annotations)(wrapper)
        return wrapper

    return decorate
