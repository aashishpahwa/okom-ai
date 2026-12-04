"""Mount the MCP server and the OAuth endpoints into the FastAPI app."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager

from fastapi import FastAPI
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Route

from api.mcp import tools  # noqa: F401 - importing registers every tool
from api.mcp.oauth import oauth_routes
from api.mcp.registry import mcp
from core.config import get_settings


def build_mcp_app() -> Starlette:
    """The SDK's Starlette app: `/mcp` behind bearer auth, stateless, SSE on POST.

    Stateless means a second API replica needs no sticky sessions. SSE on the POST
    response (`json_response=False`) is what lets a long tool call stream progress
    notifications, which is how the architect's minute-long call survives client
    timeouts.
    """
    settings = get_settings()
    hosts = settings.mcp_allowed_host_list
    if settings.is_production and not hosts:
        # The transport answers 421 to every request without an allow-list, so a deploy
        # that forgot it would look up but fail on the first tool call.
        raise RuntimeError("MCP_ALLOWED_HOSTS is required when ENV=production")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(hosts),
        allowed_hosts=hosts,
        allowed_origins=[settings.web_url, *settings.cors_origin_list],
    )
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=False,
        transport_security=security,
        host="0.0.0.0",  # noqa: S104 - the allow-list above is the actual guard
    )


def mount(app: FastAPI) -> AbstractAsyncContextManager[None]:
    """Attach the OAuth routes and the MCP app. Returns the context the lifespan must enter.

    The SDK app is attached as the endpoint of one `/mcp` route rather than mounted at
    "/": a catch-all mount would answer every unknown path with the SDK's plain-text 404
    instead of FastAPI's JSON one. A Route does not strip the path, so the sub-app still
    sees `/mcp` and its own bearer middleware still wraps it. The SDK's protected-resource
    route is never reached; ours in oauth.py serves that document.
    """
    for route in oauth_routes():
        app.router.routes.append(route)
    mcp_app = build_mcp_app()
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))
    return mcp.session_manager.run()
