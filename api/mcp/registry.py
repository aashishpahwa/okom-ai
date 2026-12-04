"""The one `MCPServer` instance. Tool modules import `mcp` from here and register on it."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl

from api.mcp.auth import OkomTokenVerifier
from core.config import get_settings
from core.repositories.agent_access import SCOPE_READ

INSTRUCTIONS = """\
Okom runs cold outreach campaigns: it finds companies that match a brief, finds and
verifies the right person at each, writes every email for that one person, sends inside
the customer's mailbox limits, and answers replies.

Start with okom_whoami to learn which workspaces the caller belongs to. Every other tool
takes a workspace_id; when the caller belongs to exactly one workspace it may be omitted.

A campaign's life: okom_create_campaign, then okom_plan_campaign to design it with the
architect (ask the person before running anything it proposes), okom_estimate_campaign to
show the cost, okom_run_campaign to research and enrich leads (spends credits, sends
nothing), okom_list_approvals and okom_resolve_approval when a human_review node waits,
and finally okom_start_sending, which is the one irreversible step and needs the
okom:send scope. Replies arrive in okom_list_inbox; the negotiator's drafts wait in
okom_list_reply_drafts.

Credits are money (1 credit = $0.0001). Tools that spend say so in their description.
"""


def _settings() -> AuthSettings:
    settings = get_settings()
    return AuthSettings(
        issuer_url=AnyHttpUrl(settings.issuer_url),
        resource_server_url=AnyHttpUrl(settings.mcp_public_url),
        # The transport-level floor. Finer scopes are checked per tool in tooling.py.
        required_scopes=[SCOPE_READ],
        validate_token_resource=True,
    )


mcp = MCPServer(
    "okom",
    title="Okom",
    instructions=INSTRUCTIONS,
    website_url="https://okom.ai",
    token_verifier=OkomTokenVerifier(),
    auth=_settings(),
)
