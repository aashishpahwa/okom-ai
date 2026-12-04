"""The decision-maker directory: who runs a company."""

from __future__ import annotations

from typing import Any

from api.mcp.auth import current_actor
from api.mcp.tooling import okom_tool, workspace_for
from api.services import directory as directory_service
from core.repositories.agent_access import SCOPE_READ


@okom_tool(SCOPE_READ, title="Who runs a company", read_only=True, idempotent=True)
async def okom_directory_lookup(
    domain: str, roles: list[str] | None = None, workspace_id: str | None = None
) -> dict[str, Any]:
    """The people Okom's directory names at a company (by domain such as acme.com): the
    founders, the CEO and other leaders, each with their title, function, whether an
    address is on record and the public page and sentence that named them. roles narrows
    to what you want ("CEO", "CTO", "Head of Sales", or "CXO" for the whole C-suite). A
    company the directory has not met returns no people; a campaign's
    find_decision_makers step is what looks one up and hands over addresses.
    """
    await workspace_for(current_actor(), workspace_id)
    return await directory_service.people_at(domain, roles=roles)
