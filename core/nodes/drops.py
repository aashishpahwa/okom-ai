"""Why a step let a lead go, written once and read everywhere.

The canvas can say "87 in, 24 out". What a person actually asks is which 63 and why, and
until now the answer was scattered: a gate wrote its verdict on the lead, a qualifier
wrote a score, a filter and a dedupe wrote nothing, and the inspector guessed by reading
whichever field it found first, so a lead dropped for having no address could show the
gate's reason for keeping it two steps earlier.

Every step that drops a lead now records a `dropped` event with a machine reason, a
sentence of detail, and the run it happened in. `describe_drop` turns the reason into
words in one place, so the inspector, the run log's dropped tab and any agent reading the
campaign agree on what a reason means.
"""

from __future__ import annotations

from typing import Any

from core import db

DROPPED = "dropped"

# Machine reasons, in the words a person reads. A reason not listed here is shown with its
# underscores turned into spaces, so a new reason is never a blank line, just a plain one.
DROP_WORDS: dict[str, str] = {
    # operating_company_gate
    "target_already_met": "the target was already met",
    "duplicate_domain": "same company as one already kept",
    "buyer_fit_rejected": "not a buyer for this brief",
    "unsupported_identity_evidence": "could not confirm who they are",
    "homepage_fetch_failed": "the homepage could not be read",
    "homepage_fetch_blocked": "the homepage blocked the reader",
    "homepage_unreadable": "the homepage had no text",
    "source_platform_not_company": "a listing, not a company",
    "redirect_to_noncompany": "redirected to a listing",
    "classifier_failed": "the classifier failed",
    "unresolved": "no homepage was found",
    "missing_company_name": "no company name to look up",
    "lookup_failed": "the homepage lookup failed",
    "resolver_failed": "the homepage lookup failed",
    "insufficient_evidence": "not enough evidence",
    "not_operating_company": "not an operating company",
    # llm_qualify
    "below_fit_threshold": "scored below the fit threshold",
    # filter_rules and dedupe
    "rule_failed": "failed a filter rule",
    "duplicate": "a duplicate of an earlier lead",
    # extract_organisations
    "page_unreadable": "the page could not be read",
    "no_organisations_on_page": "no organisation could be grounded on the page",
    # find_decision_makers
    "missing_domain": "no domain to look up",
    "no_decision_maker_found": "no decision-maker could be named with evidence",
    # human_review
    "not_selected_in_review": "not selected in review",
    # enroll_sequence
    "no_usable_email": "no email address was found",
    "llm_inferred_contact": "the address was only a model's guess",
    "unverified_email": "the address was never verified",
    "probable_email": "the domain accepts every address",
    "failed_verification": "the address failed verification",
    "declined_before_sending": "you declined them before anything was sent",
}


def describe_drop(reason: str, detail: str = "") -> str:
    """One line for a drop: the reason in words, then the step's own detail if it left any."""
    words = DROP_WORDS.get(reason) or reason.replace("_", " ").strip() or "no reason recorded"
    detail = detail.strip()
    if not detail:
        return words
    return f"{words}: {detail}"


async def record_drops(
    workspace_id: str,
    *,
    run_id: str,
    node_id: str,
    drops: list[tuple[str, str, str]],
) -> None:
    """Write one `dropped` event per (lead_id, reason, detail), in one transaction.

    Ordinary insert, not once-only: a resumed run replays its node and drops the lead again
    under the same run id, and the readers below take the newest row, so a replay updates
    the reason rather than duplicating the lead in a list.
    """
    if not drops:
        return
    async with db.transaction() as conn:
        for lead_id, reason, detail in drops:
            await conn.execute(
                "INSERT INTO lead_events (workspace_id, lead_id, event_type, node_id, payload)"
                " VALUES ($1, $2, $3, $4, $5::jsonb)",
                workspace_id,
                lead_id,
                DROPPED,
                node_id,
                {"reason": reason, "detail": (detail or "")[:500], "run_id": run_id},
            )


async def record_drop(
    workspace_id: str, lead_id: str, *, run_id: str, node_id: str, reason: str, detail: str = ""
) -> None:
    await record_drops(
        workspace_id, run_id=run_id, node_id=node_id, drops=[(lead_id, reason, detail)]
    )


def _row(record: Any) -> dict[str, Any]:
    payload = record["payload"] or {}
    reason = str(payload.get("reason") or "")
    detail = str(payload.get("detail") or "")
    return {
        "lead_id": str(record["lead_id"]),
        "node_id": record["node_id"],
        "reason": reason,
        "detail": detail,
        # Words for the reason alone, so equal reasons group; the detail stays its own field.
        "label": describe_drop(reason),
        "at": record["created_at"],
    }


async def drops_for_node(
    run_id: str, node_id: str, lead_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """The newest drop this node recorded for each of these leads in this run."""
    if not lead_ids:
        return {}
    rows = await db.fetch(
        """
        SELECT DISTINCT ON (lead_id) lead_id, node_id, payload, created_at
        FROM lead_events
        WHERE lead_id = ANY($1::uuid[]) AND node_id = $2 AND event_type = $3
          AND payload->>'run_id' = $4
        ORDER BY lead_id, created_at DESC
        """,
        lead_ids,
        node_id,
        DROPPED,
        run_id,
    )
    return {str(r["lead_id"]): _row(r) for r in rows}


async def drops_for_run(campaign_id: str, run_id: str) -> list[dict[str, Any]]:
    """Every drop in one run, newest row per (lead, node), oldest node first.

    Joined through `leads` rather than filtered on the payload alone so the query is bounded
    by the campaign's own leads; `lead_events` has no run column and needs none.
    """
    rows = await db.fetch(
        """
        SELECT DISTINCT ON (e.lead_id, e.node_id) e.lead_id, e.node_id, e.payload, e.created_at
        FROM lead_events e
        JOIN leads l ON l.id = e.lead_id
        WHERE l.campaign_id = $1 AND e.event_type = $2 AND e.payload->>'run_id' = $3
        ORDER BY e.lead_id, e.node_id, e.created_at DESC
        """,
        campaign_id,
        DROPPED,
        run_id,
    )
    return sorted((_row(r) for r in rows), key=lambda r: r["at"])
