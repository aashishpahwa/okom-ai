"""The plan catalog: read-only, seeded by migration, no payment integration behind it yet.

Nothing here changes what a workspace can do -- there is no subscription state, no checkout,
and `workspaces.plan` (a separate, older column) is not wired to this table. This exists so
a pricing surface has one place to read plan names, prices and allowances from.
"""

from __future__ import annotations

from typing import Any

from core import db


async def list_plans() -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT key, name, monthly_price_usd, annual_price_usd, credit_allowance,
               mailbox_limit, topup_price_usd_per_1000, features, description, sort_order
        FROM plans
        WHERE is_active
        ORDER BY sort_order
        """
    )
    return db.to_dicts(rows)
