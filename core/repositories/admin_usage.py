"""Platform-wide usage analysis, for setting the price of a result.

Every other aggregate in this codebase is scoped to one workspace. This one is deliberately
not: it exists so an operator can see what the product costs to run across every tenant at
once, which is the only vantage point a price can honestly be set from. `get_admin_user`
gates the one router that reads it, and nothing here is reachable from a tenant-scoped
route -- if that ever changes, this module is the tenant-isolation hole to look at first.

The question it answers is narrow: **what does one delivered result cost us?** Metering
records what each vendor operation cost; the funnel records what came out the other end.
Dividing the first by the second is the number a result price has to clear, and it is not
derivable from either table alone.

Aggregates are real SQL, not fetch-and-count-in-Python, for the reason the rest of the
repositories are: a workspace with 50k leads should cost one indexed scan per panel.
"""

from __future__ import annotations

from typing import Any

from core import db
from core.billing import pricing

# The funnel positions worth pricing against, as SQL predicates over `leads`. Ordered as the
# funnel runs, because a cost per result only means something next to the results above it:
# a cheap qualified lead that never yields a contact is not cheap.
_LEAD_RESULTS: dict[str, str] = {
    "leads_discovered": "TRUE",
    "leads_qualified": (
        "stage IN ('approved', 'awaiting_verification', 'enrolled', 'contacted',"
        " 'replied', 'closed')"
    ),
    "contacts_found": "email <> ''",
    "leads_enrolled": "stage IN ('enrolled', 'contacted', 'replied', 'closed')",
    "leads_replied": "stage IN ('replied', 'closed')",
}

_MESSAGE_RESULTS = ("emails_sent", "replies_received", "replies_interested")


def _window(days: int) -> str:
    """A bounded interval literal.

    `days` arrives as a validated int from a query param, never as user text, but the cast
    stays explicit so that remains obvious to the next reader of these f-strings.
    """
    return f"now() - interval '{int(days)} days'"


async def platform_usage(days: int = 30) -> dict[str, Any]:
    """Spend, results, and the cost of each result, across every workspace."""
    since = _window(days)

    totals = await db.fetchrow(
        f"""
        SELECT coalesce(sum(credits), 0)    AS credits,
               count(*)                     AS events,
               count(DISTINCT campaign_id)  AS campaigns,
               count(DISTINCT workspace_id) AS workspaces
        FROM usage_events
        WHERE created_at >= {since}
        """
    )
    total_credits = int((totals or {}).get("credits") or 0)

    # What was actually charged, which since billing moved to results is a different number
    # from what it cost. The gap between them is the margin, and it is the whole reason this
    # screen exists: a result price is only right relative to what producing it consumes.
    charged = await db.fetchrow(
        f"""
        SELECT coalesce(sum(credits), 0) AS credits, count(*) AS results
        FROM result_events
        WHERE created_at >= {since}
        """
    )
    charged_credits = int((charged or {}).get("credits") or 0)

    billed_by_result = await db.fetch(
        f"""
        SELECT result, count(*) AS results, coalesce(sum(credits), 0) AS credits
        FROM result_events
        WHERE created_at >= {since}
        GROUP BY result
        ORDER BY credits DESC
        """
    )

    by_operation = await db.fetch(
        f"""
        SELECT provider, operation, max(unit_kind) AS unit_kind,
               count(*)                  AS events,
               sum(units)                AS units,
               coalesce(sum(credits), 0) AS credits
        FROM usage_events
        WHERE created_at >= {since}
        GROUP BY provider, operation
        ORDER BY credits DESC
        """
    )

    # usage_events carries the graph node id; the kind lives on the run that executed it.
    # DISTINCT because a node re-run on a resumed campaign writes a second node_runs row,
    # and joining those directly would count the same usage event once per run.
    by_node_kind = await db.fetch(
        f"""
        SELECT nr.kind,
               count(*)                      AS events,
               coalesce(sum(u.credits), 0)   AS credits,
               count(DISTINCT u.campaign_id) AS campaigns
        FROM usage_events u
        JOIN (
          SELECT DISTINCT campaign_id, node_id, kind FROM node_runs
        ) nr ON nr.campaign_id = u.campaign_id AND nr.node_id = u.node_id
        WHERE u.created_at >= {since}
        GROUP BY nr.kind
        ORDER BY credits DESC
        """
    )

    lead_filters = ", ".join(
        f"count(*) FILTER (WHERE {predicate}) AS {name}"
        for name, predicate in _LEAD_RESULTS.items()
    )
    lead_counts = await db.fetchrow(f"SELECT {lead_filters} FROM leads WHERE created_at >= {since}")

    message_counts = await db.fetchrow(
        f"""
        SELECT count(*) FILTER (WHERE direction = 'outbound' AND status = 'sent')
                 AS emails_sent,
               count(*) FILTER (WHERE direction = 'inbound')
                 AS replies_received,
               count(*) FILTER (WHERE direction = 'inbound' AND reply_label = 'interested')
                 AS replies_interested
        FROM messages
        WHERE created_at >= {since}
        """
    )

    results: dict[str, int] = {
        **{name: int((lead_counts or {}).get(name) or 0) for name in _LEAD_RESULTS},
        **{name: int((message_counts or {}).get(name) or 0) for name in _MESSAGE_RESULTS},
    }

    daily = await db.fetch(
        f"""
        SELECT d::date AS day,
               coalesce(u.credits, 0) AS credits,
               coalesce(u.events, 0)  AS events
        FROM generate_series(({since})::date, current_date, '1 day') d
        LEFT JOIN (
          SELECT created_at::date AS day, sum(credits) AS credits, count(*) AS events
          FROM usage_events
          WHERE created_at >= {since}
          GROUP BY 1
        ) u ON u.day = d::date
        ORDER BY 1
        """
    )

    by_campaign = await db.fetch(
        f"""
        SELECT c.id, c.name, w.name AS workspace,
               coalesce(u.credits, 0)   AS credits,
               coalesce(r.charged, 0)   AS charged,
               coalesce(l.qualified, 0) AS leads_qualified,
               coalesce(l.contacts, 0)  AS contacts_found,
               coalesce(m.sent, 0)      AS emails_sent,
               coalesce(m.replies, 0)   AS replies_received
        FROM campaigns c
        JOIN workspaces w ON w.id = c.workspace_id
        LEFT JOIN (
          SELECT campaign_id, sum(credits) AS credits FROM usage_events
          WHERE created_at >= {since} GROUP BY 1
        ) u ON u.campaign_id = c.id
        LEFT JOIN (
          SELECT campaign_id, sum(credits) AS charged FROM result_events
          WHERE created_at >= {since} GROUP BY 1
        ) r ON r.campaign_id = c.id
        LEFT JOIN (
          SELECT campaign_id,
                 count(*) FILTER (WHERE {_LEAD_RESULTS["leads_qualified"]}) AS qualified,
                 count(*) FILTER (WHERE email <> '')                        AS contacts
          FROM leads GROUP BY 1
        ) l ON l.campaign_id = c.id
        LEFT JOIN (
          SELECT campaign_id,
                 count(*) FILTER (WHERE direction = 'outbound' AND status = 'sent') AS sent,
                 count(*) FILTER (WHERE direction = 'inbound')                       AS replies
          FROM messages GROUP BY 1
        ) m ON m.campaign_id = c.id
        WHERE coalesce(u.credits, 0) > 0
        ORDER BY credits DESC
        LIMIT 50
        """
    )

    return {
        "window_days": int(days),
        "credit_usd": pricing.CREDIT_USD,
        "totals": {
            "credits": total_credits,
            "usd": round(total_credits * pricing.CREDIT_USD, 4),
            "charged_credits": charged_credits,
            "charged_usd": round(charged_credits * pricing.CREDIT_USD, 4),
            "margin_credits": charged_credits - total_credits,
            # How many times over the charge covers the cost. None when nothing was spent:
            # dividing by zero cost would report infinite margin on an idle window.
            "margin_multiple": (
                round(charged_credits / total_credits, 2) if total_credits else None
            ),
            "results_billed": int((charged or {}).get("results") or 0),
            "events": int((totals or {}).get("events") or 0),
            "campaigns": int((totals or {}).get("campaigns") or 0),
            "workspaces": int((totals or {}).get("workspaces") or 0),
        },
        "billed_by_result": [
            {
                "result": row["result"],
                "results": int(row["results"]),
                "credits": int(row["credits"]),
                "usd": round(int(row["credits"]) * pricing.CREDIT_USD, 4),
                "price_each": pricing.result_price(row["result"]),
            }
            for row in billed_by_result
        ],
        "by_operation": [
            {
                "provider": row["provider"],
                "operation": row["operation"],
                "unit_kind": row["unit_kind"],
                "events": int(row["events"]),
                "units": float(row["units"] or 0),
                "credits": int(row["credits"]),
                "usd": round(int(row["credits"]) * pricing.CREDIT_USD, 4),
                "share": _share(int(row["credits"]), total_credits),
            }
            for row in by_operation
        ],
        "by_node_kind": [
            {
                "kind": row["kind"],
                "events": int(row["events"]),
                "campaigns": int(row["campaigns"]),
                "credits": int(row["credits"]),
                "usd": round(int(row["credits"]) * pricing.CREDIT_USD, 4),
                "share": _share(int(row["credits"]), total_credits),
            }
            for row in by_node_kind
        ],
        "results": results,
        "cost_per_result": _cost_per_result(total_credits, results),
        "daily": [
            {
                "day": row["day"].isoformat(),
                "credits": int(row["credits"]),
                "events": int(row["events"]),
            }
            for row in daily
        ],
        "by_campaign": [
            {
                "campaign_id": str(row["id"]),
                "name": row["name"],
                "workspace": row["workspace"],
                "credits": int(row["credits"]),
                "charged": int(row["charged"]),
                "leads_qualified": int(row["leads_qualified"]),
                "contacts_found": int(row["contacts_found"]),
                "emails_sent": int(row["emails_sent"]),
                "replies_received": int(row["replies_received"]),
                "credits_per_qualified_lead": _per(
                    int(row["credits"]), int(row["leads_qualified"])
                ),
                "credits_per_contact": _per(int(row["credits"]), int(row["contacts_found"])),
            }
            for row in by_campaign
        ],
    }


def _share(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _per(credits: int, count: int) -> int | None:
    """Credits per result, or None when nothing was produced.

    None rather than 0: a campaign that spent credits and produced no results has an
    undefined cost per result, not a free one, and showing 0 there is how a pricing model
    talks itself into a number that cannot cover its own inputs.
    """
    return round(credits / count) if count else None


def _cost_per_result(total_credits: int, results: dict[str, int]) -> list[dict[str, Any]]:
    """Blended cost of each result across the whole window.

    Blended on purpose. A price has to hold over the mix of campaigns actually run, not over
    the best one, and the per-campaign rows are where the variance is read.
    """
    rows: list[dict[str, Any]] = []
    for name, count in results.items():
        per = _per(total_credits, count)
        rows.append(
            {
                "result": name,
                "count": count,
                "credits_each": per,
                "usd_each": round(per * pricing.CREDIT_USD, 4) if per is not None else None,
            }
        )
    return rows
