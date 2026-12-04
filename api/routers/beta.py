"""Closed-beta endpoints.

Two audiences, one rule. The access request form is public; the status and redeem routes
need a session; the three under /beta/requests need an operator. The gate on workspace
creation lives in the workspaces router and calls into the same repository, so there is
exactly one definition of "has access".

The operator routes are the console behind `scripts/beta_invite.py`, which stays: a box
with a shell is the recovery path when nobody has the flag yet.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from api.auth import CurrentUser, get_admin_user, get_current_user
from api.schemas import (
    AccessRequestResponse,
    AdminEmailRequest,
    BetaRequestResponse,
    BetaStatusResponse,
    RedeemInviteRequest,
    RequestAccessRequest,
)
from core.config import get_settings
from core.repositories import beta

router = APIRouter(prefix="/beta", tags=["beta"])


@router.post("/access-requests", response_model=AccessRequestResponse, status_code=202)
async def request_access(body: RequestAccessRequest) -> dict[str, Any]:
    """Public. Records the request; returns the same shape whether it was new or a repeat.

    Deliberately does not reveal whether the address was already invited: the response is
    read by whoever typed the address, which is not necessarily its owner.
    """
    await beta.request_access(
        body.email,
        name=body.name,
        company=body.company,
        website=body.website,
        use_case=body.use_case,
        monthly_volume=body.monthly_volume,
    )
    return {"email": body.email.lower(), "status": "received"}


@router.get("/status", response_model=BetaStatusResponse)
async def status(user: CurrentUser = Depends(get_current_user)) -> dict[str, Any]:
    gated = get_settings().beta_gate_enabled
    return {
        "gated": gated,
        "has_access": (not gated) or await beta.has_access(user.id),
    }


@router.post("/redeem", response_model=BetaStatusResponse)
async def redeem(
    body: RedeemInviteRequest, user: CurrentUser = Depends(get_current_user)
) -> dict[str, Any]:
    await beta.redeem(body.code, user.id)
    return {"gated": get_settings().beta_gate_enabled, "has_access": True}


# ─── Operator ────────────────────────────────────────────────────────────────


@router.get("/requests", response_model=list[BetaRequestResponse])
async def list_requests(
    status: str | None = None, _: CurrentUser = Depends(get_admin_user)
) -> list[dict[str, Any]]:
    """Every request, newest states included, optionally filtered to one status."""
    return await beta.list_requests(status)


@router.post("/requests/invite", response_model=BetaRequestResponse)
async def invite(
    body: AdminEmailRequest, _: CurrentUser = Depends(get_admin_user)
) -> dict[str, Any]:
    """Approve an address and mint its code.

    Creates the row if that address never applied, so someone met on a call can be invited
    without being sent to the form first. Re-inviting reissues; an already redeemed row is
    a conflict rather than a silent new code, because reissuing would strand the old one.
    """
    return await beta.invite(body.email)


@router.post("/requests/decline", response_model=BetaRequestResponse)
async def decline(
    body: AdminEmailRequest, _: CurrentUser = Depends(get_admin_user)
) -> dict[str, Any]:
    return await beta.decline(body.email)
