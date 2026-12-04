"""Agent access, end to end against Postgres: personal access tokens, the MCP tools
behind them, and the OAuth flow an MCP client walks to get its own.

The HTTP tests build a small FastAPI app with the same routers and the same MCP mount as
api/main.py, because the SDK's session manager can only be run once per instance and
each test wants a fresh one. The in-process tests talk to the MCPServer directly, with
the caller set through `actor_override`, which is exactly what a credential resolves to.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.conftest import requires_db

pytestmark = [requires_db]

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-06-18",
}


def as_user(handle: str) -> dict[str, str]:
    return {"X-Dev-User": handle}


@pytest.fixture
def serve(clean_db: None):  # noqa: ANN201
    """A factory for an HTTP client over a fresh app: the REST routers plus /mcp.

    A context manager rather than a yielding fixture on purpose: the MCP session manager
    holds an anyio task group, and entering it in one task and leaving it in another
    (which is what an async fixture's setup and teardown do) makes anyio refuse to exit
    the cancel scope. Tests enter and leave it in their own task.
    """
    os.environ["AUTH_DEV_MODE"] = "true"
    os.environ["ENV"] = "test"

    from core.config import get_settings

    get_settings.cache_clear()

    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    from api.main import handle_domain_error
    from api.mcp import server as mcp_server
    from api.routers import agent_access as agent_access_router
    from api.routers import workspaces as workspaces_router
    from core.errors import OutreachError

    @asynccontextmanager
    async def factory() -> AsyncIterator[httpx.AsyncClient]:
        app = FastAPI()
        app.add_exception_handler(OutreachError, handle_domain_error)  # type: ignore[arg-type]
        app.include_router(workspaces_router.router)
        app.include_router(agent_access_router.router)
        lifespan = mcp_server.mount(app)
        async with lifespan:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://localhost:8000"
            ) as client:
                yield client

    yield factory
    get_settings.cache_clear()


def _rpc_payload(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC message in a response, whether it came as JSON or as one SSE event."""
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                message = json.loads(line[5:].strip())
                if "result" in message or "error" in message:
                    return message
        raise AssertionError(f"no JSON-RPC message in stream: {response.text[:300]}")
    return response.json()


async def call_tool(
    http: httpx.AsyncClient, token: str, name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    response = await http.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert response.status_code == 200, response.text
    message = _rpc_payload(response)
    assert "result" in message, message
    return message["result"]


# ─── Discovery and the bearer contract ───────────────────────────────────────


async def test_mcp_advertises_its_metadata_and_refuses_anonymous_calls(serve) -> None:
    async with serve() as http:
        resource = await http.get("/.well-known/oauth-protected-resource/mcp")
        assert resource.status_code == 200
        body = resource.json()
        assert body["resource"].rstrip("/").endswith("/mcp")
        assert body["scopes_supported"] == ["okom:read", "okom:write", "okom:send"]
        assert body["authorization_servers"] == ["http://localhost:8000/"] or body[
            "authorization_servers"
        ] == ["http://localhost:8000"]

        # The bare well-known path, for a client that does not know to append the
        # resource's own path component -- same document, since MCP is the only
        # protected resource this origin has.
        bare_resource = await http.get("/.well-known/oauth-protected-resource")
        assert bare_resource.status_code == 200
        assert bare_resource.json() == body

        server = await http.get("/.well-known/oauth-authorization-server")
        assert server.status_code == 200
        metadata = server.json()
        assert metadata["authorization_endpoint"].endswith("/oauth/authorize")
        assert metadata["token_endpoint"].endswith("/oauth/token")
        assert metadata["registration_endpoint"].endswith("/oauth/register")
        assert metadata["code_challenge_methods_supported"] == ["S256"]
        assert metadata["client_id_metadata_document_supported"] is True

        anonymous = await http.post(
            "/mcp", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert anonymous.status_code == 401
        assert "resource_metadata=" in anonymous.headers["www-authenticate"]

        garbage = await http.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": "Bearer okom_pat_not-a-real-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert garbage.status_code == 401


# ─── Personal access tokens ──────────────────────────────────────────────────


async def test_a_personal_access_token_reaches_the_tools(serve, workspace: dict) -> None:
    async with serve() as http:
        from core import db
        from core.repositories import agent_access

        pat = await agent_access.create_pat(
            workspace["user_id"], name="Claude Code", scopes=["okom:read"]
        )
        token = pat["token"]
        assert token.startswith("okom_pat_")

        whoami = await call_tool(http, token, "okom_whoami")
        assert whoami.get("isError") is not True
        data = whoami["structuredContent"]
        assert data["user"]["id"] == workspace["user_id"]
        assert [w["id"] for w in data["workspaces"]] == [workspace["id"]]
        assert data["connection"]["scopes"] == ["okom:read"]

        # Read-only token: a write tool is refused before it does anything.
        refused = await call_tool(http, token, "okom_create_campaign", {"name": "Nope"})
        assert refused["isError"] is True
        assert "okom:write" in refused["content"][0]["text"]

        rows = await db.fetch("SELECT tool, ok FROM agent_actions ORDER BY created_at")
        assert [(r["tool"], r["ok"]) for r in rows] == [
            ("okom_whoami", True),
            ("okom_create_campaign", False),
        ]

        await agent_access.revoke_pat(workspace["user_id"], pat["id"])
        revoked = await http.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert revoked.status_code == 401


async def test_tokens_are_managed_over_http(serve) -> None:
    async with serve() as http:
        created = await http.post(
            "/agent-access/tokens",
            json={"name": "Laptop", "scopes": ["okom:read", "okom:write"]},
            headers=as_user("sam@acme.test"),
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["token"].startswith("okom_pat_")
        assert body["scopes"] == ["okom:read", "okom:write"]

        listed = await http.get("/agent-access/tokens", headers=as_user("sam@acme.test"))
        assert [t["prefix"] for t in listed.json()] == [body["prefix"]]
        assert "token" not in listed.json()[0]

        # Somebody else's list does not show it, and cannot revoke it.
        other = await http.get("/agent-access/tokens", headers=as_user("eve@acme.test"))
        assert other.json() == []
        stolen = await http.delete(
            f"/agent-access/tokens/{body['id']}", headers=as_user("eve@acme.test")
        )
        assert stolen.status_code == 404

        gone = await http.delete(
            f"/agent-access/tokens/{body['id']}", headers=as_user("sam@acme.test")
        )
        assert gone.status_code == 204
        assert (
            await http.get("/agent-access/tokens", headers=as_user("sam@acme.test"))
        ).json() == []


# ─── The tools, in process ───────────────────────────────────────────────────


def _actor(user_id: str, scopes: list[str], workspace_id: str | None = None):  # noqa: ANN202
    from api.auth import CurrentUser
    from api.mcp.auth import Actor

    return Actor(
        user=CurrentUser(id=user_id, auth_user_id="auth_test", email="t@example.test"),
        scopes=scopes,
        credential="pat:test",
        client_name="Tests",
        workspace_id=workspace_id,
    )


def _result(call: Any) -> dict[str, Any]:
    if call.is_error:
        raise AssertionError(call.content[0].text)
    return call.structured_content


def _error(call: Any) -> str:
    assert call.is_error, "expected the tool to fail"
    return call.content[0].text


async def test_tools_resolve_the_default_workspace_and_share_the_api_services(
    workspace: dict,
) -> None:
    from mcp import Client

    from api.mcp.auth import actor_override
    from api.mcp.registry import mcp
    from core import db

    reset = actor_override.set(
        _actor(workspace["user_id"], ["okom:read", "okom:write", "okom:send"])
    )
    try:
        async with Client(mcp) as client:
            empty = _result(await client.call_tool("okom_list_campaigns", {}))
            assert empty["total"] == 0

            created = _result(
                await client.call_tool(
                    "okom_create_campaign", {"name": "Q4 fintech", "goal_prompt": "CFOs"}
                )
            )
            campaign_id = created["id"]

            renamed = _result(
                await client.call_tool(
                    "okom_update_campaign", {"campaign_id": campaign_id, "name": "Q4 CFOs"}
                )
            )
            assert renamed["name"] == "Q4 CFOs"

            detail = _result(
                await client.call_tool("okom_get_campaign", {"campaign_id": campaign_id})
            )
            assert detail["campaign"]["name"] == "Q4 CFOs"
            assert detail["budget"]["cap"] == 0

            # The irreversible step previews first and refuses without a mailbox.
            preview = _result(
                await client.call_tool("okom_start_sending", {"campaign_id": campaign_id})
            )
            assert preview["mailbox"] is None and "confirm" in preview
            assert "mailbox" in _error(
                await client.call_tool(
                    "okom_start_sending", {"campaign_id": campaign_id, "confirm": True}
                )
            )

            # Delete asks for confirmation too.
            dry = _result(
                await client.call_tool("okom_delete_campaign", {"campaign_id": campaign_id})
            )
            assert dry["would_delete"]["id"] == campaign_id
            gone = _result(
                await client.call_tool(
                    "okom_delete_campaign", {"campaign_id": campaign_id, "confirm": True}
                )
            )
            assert gone["deleted"] == campaign_id
            assert "not found" in _error(
                await client.call_tool("okom_get_campaign", {"campaign_id": campaign_id})
            )
    finally:
        actor_override.reset(reset)

    rows = await db.fetch("SELECT tool FROM agent_actions ORDER BY created_at")
    tools = [r["tool"] for r in rows]
    assert tools[:2] == ["okom_list_campaigns", "okom_create_campaign"]
    assert "okom_start_sending" in tools and "okom_delete_campaign" in tools
    failed = await db.fetchval("SELECT count(*) FROM agent_actions WHERE NOT ok")
    assert failed == 2  # the refused start and the get after delete


async def test_tools_keep_tenants_apart(workspace: dict) -> None:
    from mcp import Client

    from api.mcp.auth import actor_override
    from api.mcp.registry import mcp
    from core import db
    from core.repositories import workspaces

    other_user = str(
        await db.fetchval(
            "SELECT sync_auth_user($1, $2, $3)", "auth_other", "other@example.test", "Other"
        )
    )
    other = await workspaces.create(name="Other Co", owner_user_id=other_user, credit_grant=0)

    # A member of one workspace cannot read another by naming it.
    reset = actor_override.set(_actor(workspace["user_id"], ["okom:read"]))
    try:
        async with Client(mcp) as client:
            mine = _result(await client.call_tool("okom_get_settings", {}))
            assert mine["id"] == workspace["id"]
            _error(await client.call_tool("okom_get_settings", {"workspace_id": other["id"]}))
    finally:
        actor_override.reset(reset)

    # A credential pinned to a workspace refuses every other id, even one the user is in.
    await workspaces.add_member(other["id"], workspace["user_id"], role="member")
    reset = actor_override.set(
        _actor(workspace["user_id"], ["okom:read"], workspace_id=workspace["id"])
    )
    try:
        async with Client(mcp) as client:
            who = _result(await client.call_tool("okom_whoami", {}))
            assert [w["id"] for w in who["workspaces"]] == [workspace["id"]]
            assert "limited to one workspace" in _error(
                await client.call_tool("okom_get_settings", {"workspace_id": other["id"]})
            )
            # And omitting the id resolves to the pinned one, not to "you have two".
            assert _result(await client.call_tool("okom_get_settings", {}))["id"] == workspace["id"]
    finally:
        actor_override.reset(reset)


# ─── OAuth: what Claude.ai, Claude Code and Codex do when a person clicks Connect ──


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


async def _register(http: httpx.AsyncClient) -> str:
    response = await http.post(
        "/oauth/register",
        json={
            "client_name": "Test MCP client",
            "redirect_uris": ["http://127.0.0.1:9999/callback"],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["client_id"]


async def test_the_oauth_flow_end_to_end(serve) -> None:
    async with serve() as http:
        user = as_user("sam@acme.test")
        ws = (await http.post("/workspaces", json={"name": "Acme"}, headers=user)).json()

        client_id = await _register(http)
        verifier, challenge = _pkce()
        redirect_uri = "http://127.0.0.1:5555/callback"  # a different loopback port than registered

        authorize = await http.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
                "scope": "okom:read okom:write okom:send",
                "resource": "http://localhost:8000/mcp",
            },
        )
        assert authorize.status_code == 302, authorize.text
        consent_url = urlparse(authorize.headers["location"])
        assert consent_url.path == "/connect/authorize"
        signed = parse_qs(consent_url.query)["request"][0]

        # The consent page asks the API what it is being asked to approve.
        preview = await http.get("/oauth/consent", params={"request": signed}, headers=user)
        assert preview.status_code == 200, preview.text
        shown = preview.json()
        assert shown["client_name"] == "Test MCP client"
        assert shown["is_loopback"] is True
        assert shown["scopes"] == ["okom:read", "okom:write", "okom:send"]
        assert [w["id"] for w in shown["workspaces"]] == [ws["id"]]

        # The person grants less than was asked: no sending.
        decided = await http.post(
            "/oauth/consent",
            json={"request": signed, "approve": True, "scopes": ["okom:read", "okom:write"]},
            headers=user,
        )
        assert decided.status_code == 200, decided.text
        back = urlparse(decided.json()["redirect_to"])
        assert f"{back.scheme}://{back.netloc}{back.path}" == redirect_uri
        query = parse_qs(back.query)
        assert query["state"] == ["xyz"]
        assert query["iss"] == ["http://localhost:8000"]
        code = query["code"][0]

        # Wrong verifier: refused, and the code is still good.
        wrong = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": "not-the-verifier",
                "resource": "http://localhost:8000/mcp",
            },
        )
        assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"

        exchanged = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": "http://localhost:8000/mcp",
            },
        )
        assert exchanged.status_code == 200, exchanged.text
        tokens = exchanged.json()
        assert tokens["token_type"].lower() == "bearer"
        assert tokens["scope"] == "okom:read okom:write"

        # A code is single use.
        replay = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        )
        assert replay.status_code == 400

        whoami = await call_tool(http, tokens["access_token"], "okom_whoami")
        data = whoami["structuredContent"]
        assert data["connection"]["client"] == "Test MCP client"
        assert data["connection"]["scopes"] == ["okom:read", "okom:write"]
        assert [w["id"] for w in data["workspaces"]] == [ws["id"]]

        sending = await call_tool(
            http,
            tokens["access_token"],
            "okom_start_sending",
            {"campaign_id": "x", "confirm": True},
        )
        assert sending["isError"] is True and "okom:send" in sending["content"][0]["text"]

        # Refresh rotates; the spent refresh token is dead.
        refreshed = await http.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": client_id,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        fresh = refreshed.json()
        assert fresh["access_token"] != tokens["access_token"]
        again = await http.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": client_id,
            },
        )
        assert again.status_code == 400

        # The person sees the connection in Settings and can cut it off.
        connections = (await http.get("/agent-access/connections", headers=user)).json()
        assert [c["client_name"] for c in connections] == ["Test MCP client"]
        assert connections[0]["scopes"] == ["okom:read", "okom:write"]
        revoked = await http.delete(
            f"/agent-access/connections/{connections[0]['id']}", headers=user
        )
        assert revoked.status_code == 204

        dead = await http.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": f"Bearer {fresh['access_token']}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert dead.status_code == 401


async def test_consent_can_be_declined_and_the_resource_is_checked(serve) -> None:
    async with serve() as http:
        user = as_user("sam@acme.test")
        client_id = await _register(http)
        _, challenge = _pkce()
        base = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9999/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "abc",
        }

        # A token for some other resource is refused before the person sees anything.
        elsewhere = await http.get(
            "/oauth/authorize", params={**base, "resource": "https://evil.example/mcp"}
        )
        assert elsewhere.status_code == 302
        assert "error=invalid_target" in elsewhere.headers["location"]

        authorize = await http.get("/oauth/authorize", params=base)
        signed = parse_qs(urlparse(authorize.headers["location"]).query)["request"][0]
        declined = await http.post(
            "/oauth/consent", json={"request": signed, "approve": False}, headers=user
        )
        assert declined.status_code == 200
        query = parse_qs(urlparse(declined.json()["redirect_to"]).query)
        assert query["error"] == ["access_denied"] and query["state"] == ["abc"]

        # A tampered request is refused outright. Corrupt the version byte at the front:
        # a character appended after the base64 padding is ignored by some Python releases.
        forged = await http.post(
            "/oauth/consent", json={"request": "x" + signed, "approve": True}, headers=user
        )
        assert forged.status_code == 422
