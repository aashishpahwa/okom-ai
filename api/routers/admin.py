"""Operator console endpoints that are not about the beta list.

Everything here reads across every tenant, which no other router does. That is the point of
an operator console, and it is also why `get_admin_user` is not optional on any route in
this file: `app_users.is_admin` is the only thing standing between this and a tenant
isolation breach, so a route added here without that dependency is a review reject.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from api.auth import CurrentUser, get_admin_user
from api.schemas import PlatformUsageResponse
from core.repositories import admin_usage

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/usage", response_model=PlatformUsageResponse)
async def usage(
    days: int = Query(default=30, ge=1, le=365),
    _: CurrentUser = Depends(get_admin_user),
) -> dict[str, Any]:
    """What the platform spent, what it produced, and the cost of each result.

    The window is capped at a year because these are unindexed-by-date aggregates over the
    whole estate; a caller asking for "everything" should ask for 365 and know that is what
    they are getting.
    """
    return await admin_usage.platform_usage(days)
