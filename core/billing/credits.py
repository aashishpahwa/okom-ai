"""Credit grants, debits and usage recording.

Every metered provider call funnels through here. The actual balance arithmetic lives in
the `debit_credits` / `grant_credits` SQL functions so it happens under a row lock — see
the billing migration for why doing it in Python would be a lost-update race.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import structlog

from core import db
from core.billing import pricing
from core.config import get_settings
from core.errors import InsufficientCredits

log = structlog.get_logger(__name__)


async def balance(workspace_id: str) -> int:
    value = await db.fetchval("SELECT credit_balance FROM workspaces WHERE id = $1", workspace_id)
    return int(value or 0)


async def grant(
    workspace_id: str,
    amount: int,
    reason: str,
    *,
    ref_type: str = "",
    ref_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    conn: asyncpg.Connection | None = None,
) -> int:
    sql = "SELECT grant_credits($1, $2, $3, $4, $5, $6::jsonb)"
    args = (workspace_id, amount, reason, ref_type, ref_id, metadata or {})
    value = await (conn.fetchval(sql, *args) if conn else db.fetchval(sql, *args))
    return int(value or 0)


async def debit(
    workspace_id: str,
    amount: int,
    reason: str,
    *,
    ref_type: str = "",
    ref_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    conn: asyncpg.Connection | None = None,
) -> int:
    """Spend credits, or raise InsufficientCredits.

    The SQL function returns NULL when the workspace cannot afford the debit; nothing is
    written in that case, so a caller that catches the error has not been charged.
    """
    floor = get_settings().credit_floor
    sql = "SELECT debit_credits($1, $2, $3, $4, $5, $6, $7::jsonb)"
    args = (
        workspace_id,
        amount,
        reason,
        ref_type,
        ref_id,
        floor,
        metadata or {},
    )
    value = await (conn.fetchval(sql, *args) if conn else db.fetchval(sql, *args))

    if value is None:
        raise InsufficientCredits(
            workspace_id=workspace_id, required=amount, balance=await balance(workspace_id)
        )
    return int(value)


async def record_usage(
    workspace_id: str,
    provider: str,
    operation: str,
    units: float,
    *,
    campaign_id: str | None = None,
    node_id: str = "",
    credits: int | None = None,
    metadata: dict[str, Any] | None = None,
    explicit_price: pricing.Price | None = None,
    conn: asyncpg.Connection | None = None,
) -> int:
    """Record what an operation cost us. Returns that cost in credits.

    **This does not charge the customer.** Vendor operations are our cost of goods, not the
    customer's invoice; they are billed for delivered results instead (`charge_result`).
    Metering stays at full fidelity because the result price has to be set from it: without
    a record of what a contact costs to produce, there is nothing to price against.

    Usage is recorded even when the operation is unpriced (credits 0), so a pricing gap is
    visible in reporting rather than invisible in the accounts. The cost and the usage row
    land in one transaction, so `campaigns.cost_credits` can never drift from the
    usage_events it summarises.
    """
    price = explicit_price or pricing.price_for(provider, operation)
    cost = (
        credits
        if credits is not None
        else (
            pricing.credits_for_price(price, units)
            if price is not None
            else pricing.credits_for(provider, operation, units)
        )
    )

    sql = """
        INSERT INTO usage_events
            (workspace_id, campaign_id, node_id, provider, operation, units, unit_kind,
             credits, metadata)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb)
    """
    args = (
        # The directory builder works for the platform, not a tenant, and meters under no
        # workspace at all (the column allows NULL since 20260910000100_directory.sql).
        workspace_id or None,
        campaign_id,
        node_id,
        provider,
        operation,
        units,
        price.unit_kind if price else "",
        cost,
        metadata or {},
    )

    async def _write(c: asyncpg.Connection) -> None:
        if cost > 0 and campaign_id:
            await c.execute(
                "UPDATE campaigns SET cost_credits = cost_credits + $2 WHERE id = $1",
                campaign_id,
                cost,
            )
        await c.execute(sql, *args)

    if conn is not None:
        await _write(conn)
    else:
        async with db.transaction() as c:
            await _write(c)

    return cost


async def charge_result(
    workspace_id: str,
    result: str,
    *,
    campaign_id: str | None = None,
    lead_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    conn: asyncpg.Connection | None = None,
) -> int:
    """Charge for one delivered result. Returns credits charged, or 0 if already charged.

    **Idempotent by construction.** The `result_events` unique index, not the caller, is
    what stops a lead being billed twice: a resumed campaign re-running its contact-finding
    node inserts nothing the second time and is charged nothing. Callers therefore do not
    need to know whether they are a re-run, which is the only way this stays correct -- a
    node that had to check first would have a race between the check and the charge.

    Raises InsufficientCredits when the workspace cannot pay. The transaction rolls back, so
    the result is not recorded as billed and the node fails rather than delivering work
    nobody is paying for.
    """
    price = pricing.result_price(result)

    claim = """
        INSERT INTO result_events (workspace_id, campaign_id, lead_id, result, credits, metadata)
        VALUES ($1, $2, $3, $4, $5, $6::jsonb)
        ON CONFLICT DO NOTHING
        RETURNING id
    """

    async def _write(c: asyncpg.Connection) -> int:
        claimed = await c.fetchval(
            claim, workspace_id, campaign_id, lead_id, result, price, metadata or {}
        )
        if claimed is None:
            # Already charged for this lead. Not an error, and not a second bill.
            return 0

        if price > 0:
            await debit(
                workspace_id,
                price,
                reason=f"result.{result}",
                ref_type="result",
                ref_id=campaign_id,
                metadata={"lead_id": lead_id, "result": result},
                conn=c,
            )
            if campaign_id:
                await c.execute(
                    "UPDATE campaigns SET spent_credits = spent_credits + $2 WHERE id = $1",
                    campaign_id,
                    price,
                )
        return price

    if conn is not None:
        return await _write(conn)
    async with db.transaction() as c:
        return await _write(c)


async def campaign_billing(campaign_id: str) -> tuple[int, int]:
    """(charged to the customer, cost to us) for one campaign, in credits."""
    row = await db.fetchrow(
        "SELECT spent_credits, cost_credits FROM campaigns WHERE id = $1", campaign_id
    )
    if row is None:
        return (0, 0)
    return (int(row["spent_credits"] or 0), int(row["cost_credits"] or 0))


async def ensure_affordable(workspace_id: str, estimated: int) -> None:
    """Cheap pre-flight check before starting expensive work.

    Not a substitute for the debit-time guard — the balance can change between this call and
    the spend — but it lets a campaign refuse to start rather than dying halfway through and
    leaving a half-researched lead list behind.

    `estimated` is what the run is expected to be *charged*: results delivered at their
    result price, not vendor operations. Vendor work no longer touches the balance, so
    estimating it here would refuse runs the workspace can comfortably afford.
    """
    current = await balance(workspace_id)
    floor = get_settings().credit_floor
    if current - estimated < floor:
        raise InsufficientCredits(workspace_id=workspace_id, required=estimated, balance=current)
