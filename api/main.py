"""FastAPI application.

Connects to Neon as an owner role, so tenancy is enforced in the repository layer (see
core/repositories/workspaces.require_member) with RLS as defence in depth.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.auth import CurrentUser, get_current_user
from api.mcp import server as mcp_server
from api.routers import admin as admin_router
from api.routers import agent_access as agent_access_router
from api.routers import beta as beta_router
from api.routers import campaigns as campaigns_router
from api.routers import directory as directory_router
from api.routers import mailboxes as mailboxes_router
from api.routers import workspaces as workspaces_router
from api.schemas import PlanResponse, UserResponse
from core import db
from core.billing import plans as plans_repo
from core.config import get_settings
from core.errors import OutreachError
from core.repositories import beta as beta_repo

log = structlog.get_logger(__name__)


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


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = get_settings()
    await db.get_pool()
    log.info("api.start", env=settings.env, auth_dev_mode=settings.auth_dev_mode)
    # Mounting disables the MCP SDK's own lifespan; without this the first /mcp request
    # fails with "session manager not running".
    async with mcp_lifespan:
        yield
    await db.close_pool()


app = FastAPI(
    title="Okom by Koso API",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_credentials=True,  # Better Auth uses a session cookie
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(OutreachError)
async def handle_domain_error(_request: Request, exc: OutreachError) -> JSONResponse:
    """One place mapping domain errors to HTTP, so handlers can raise meaningfully."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": type(exc).__name__, "message": exc.message, **exc.context},
    )


@app.exception_handler(asyncpg.DataError)
async def handle_malformed_id(_request: Request, exc: asyncpg.DataError) -> JSONResponse:
    """A path id that is not a UUID names nothing, so it is a 404, not a crash.

    Every id column is a uuid and every route reads its ids straight from the path, so a
    typo in a pasted link (`/workspaces/abc`) used to reach asyncpg, fail to encode, and
    surface as a 500 with no CORS headers and no message. Anything else asyncpg rejects
    as a DataError is still a bug and stays a 500.
    """
    if "invalid UUID" not in str(exc):
        raise exc
    return JSONResponse(
        status_code=404,
        content={"error": "NotFound", "message": "Nothing matches that id."},
    )


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    # Touches the database: a process that cannot reach Neon is not healthy, however
    # willing it is to answer HTTP.
    await db.fetchval("SELECT 1")
    return {"status": "ok"}


@app.get("/me", response_model=UserResponse, tags=["auth"])
async def me(user: CurrentUser = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "is_admin": user.is_admin,
        # Carried on the call the app already makes on every page, so a new request is
        # visible without the operator thinking to open the console.
        "beta_pending": await beta_repo.pending_count() if user.is_admin else 0,
    }


@app.get("/plans", response_model=list[PlanResponse], tags=["billing"])
async def list_plans() -> list[dict[str, Any]]:
    """The plan catalog. Public and read-only: no payment integration sits behind it yet."""
    return await plans_repo.list_plans()


app.include_router(workspaces_router.router)
app.include_router(beta_router.router)
app.include_router(campaigns_router.router)
app.include_router(directory_router.router)
app.include_router(mailboxes_router.router)
app.include_router(agent_access_router.router)
app.include_router(admin_router.router)

# The MCP server (/mcp) and the OAuth endpoints (/oauth/*, /.well-known/oauth-*). Last,
# because the SDK app is mounted at "/" and must only see what nothing above claimed.
mcp_lifespan = mcp_server.mount(app)
