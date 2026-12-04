"""Okom as an OAuth 2.1 authorization server for its own MCP resource.

The identity provider (Neon Auth) is managed and cannot issue tokens for us, so the
authorization server lives here. The MCP SDK ships the endpoint handlers; this module
gives them a provider over Postgres and mounts them at `/oauth/*`, with the discovery
documents at the origin root where RFC 8414 and RFC 9728 say they must be.

The one step the SDK cannot do is know who the person is. `authorize()` therefore hands
the browser to the SPA's consent page with a signed, short-lived description of the
request; the page shows the client and the scopes, and posts the person's decision back
to `POST /oauth/consent` with their Better Auth token. That endpoint mints the code.

Client registration accepts both RFC 7591 dynamic registration (what the Claude clients
do today) and Client ID Metadata Documents (an https URL as the client id, which Codex
prefers). Loopback redirect URIs match on any port, per RFC 8252.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from collections import defaultdict
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
import structlog
from cryptography.fernet import InvalidToken
from mcp.server.auth.errors import stringify_pydantic_error
from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.metadata import MetadataHandler, ProtectedResourceMetadataHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.handlers.revoke import RevocationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
)
from mcp.server.auth.settings import ClientRegistrationOptions
from mcp.shared.auth import (
    InvalidRedirectUriError,
    OAuthClientInformationFull,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)
from pydantic import AnyHttpUrl, AnyUrl
from pydantic import ValidationError as PydanticValidationError
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, request_response
from starlette.types import ASGIApp

from core.config import get_settings
from core.errors import Forbidden, ValidationError
from core.repositories import agent_access
from core.security import decrypt_within, encrypt

log = structlog.get_logger()

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
CONSENT_TTL_SECONDS = 600
CIMD_MAX_BYTES = 16 * 1024
CIMD_TIMEOUT_SECONDS = 5.0
CIMD_REFRESH_SECONDS = 3600
AUTH_METHODS = ["none", "client_secret_post", "client_secret_basic"]


class OkomClient(OAuthClientInformationFull):
    """A registered client whose loopback redirect URIs match on any port (RFC 8252)."""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is None:
            return super().validate_redirect_uri(None)
        if str(redirect_uri) in {str(u) for u in self.redirect_uris or []}:
            return redirect_uri
        given = urlparse(str(redirect_uri))
        if given.hostname in LOOPBACK_HOSTS:
            for registered in self.redirect_uris or []:
                known = urlparse(str(registered))
                if (
                    known.hostname in LOOPBACK_HOSTS
                    and known.scheme == given.scheme
                    and known.path == given.path
                ):
                    return redirect_uri
        raise InvalidRedirectUriError(f"Redirect URI '{redirect_uri}' not registered for client")


class OkomAuthorizationCode(AuthorizationCode):
    grant_id: str


def _client_from_row(row: dict[str, Any]) -> OkomClient:
    return OkomClient(
        client_id=row["client_id"],
        client_secret=row.get("client_secret"),
        client_name=row.get("client_name") or None,
        client_uri=row.get("client_uri") or None,
        redirect_uris=[AnyUrl(u) for u in row.get("redirect_uris") or []],
        grant_types=list(row.get("grant_types") or []),
        response_types=list(row.get("response_types") or ["code"]),
        token_endpoint_auth_method=row.get("token_endpoint_auth_method") or "none",
        scope=row.get("scope") or None,
    )


# ─── Client ID Metadata Documents ────────────────────────────────────────────


def _public_https_url(url: str) -> bool:
    """https, with a path, resolving only to public addresses. Refuses SSRF bait."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path in ("", "/"):
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            return False
    return True


async def _fetch_cimd(client_id: str) -> OkomClient | None:
    if not _public_https_url(client_id):
        return None
    try:
        async with httpx.AsyncClient(
            timeout=CIMD_TIMEOUT_SECONDS, follow_redirects=False, max_redirects=0
        ) as http:
            response = await http.get(client_id, headers={"Accept": "application/json"})
        if response.status_code != 200 or len(response.content) > CIMD_MAX_BYTES:
            return None
        document = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(document, dict) or document.get("client_id") != client_id:
        return None
    try:
        parsed = OAuthClientInformationFull.model_validate(document)
    except PydanticValidationError as exc:
        log.info("mcp.cimd_invalid", client_id=client_id, error=stringify_pydantic_error(exc))
        return None
    if not parsed.redirect_uris:
        return None
    await agent_access.upsert_client(
        client_id,
        client_secret=None,
        client_name=parsed.client_name or urlparse(client_id).hostname or "",
        client_uri=str(parsed.client_uri) if parsed.client_uri else "",
        redirect_uris=[str(u) for u in parsed.redirect_uris],
        grant_types=list(parsed.grant_types) or ["authorization_code", "refresh_token"],
        response_types=list(parsed.response_types) or ["code"],
        token_endpoint_auth_method=parsed.token_endpoint_auth_method or "none",
        scope=" ".join(agent_access.SCOPES),
        source="cimd",
        metadata={**document, "fetched_at": time.time()},
    )
    row = await agent_access.get_client(client_id)
    return _client_from_row(row) if row else None


# ─── The provider ────────────────────────────────────────────────────────────


class OkomAuthorizationServerProvider:
    """`OAuthAuthorizationServerProvider` over `core/repositories/agent_access.py`."""

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        row = await agent_access.get_client(client_id)
        if row is not None:
            if row.get("source") == "cimd":
                fetched = float((row.get("metadata") or {}).get("fetched_at") or 0)
                if time.time() - fetched > CIMD_REFRESH_SECONDS:
                    refreshed = await _fetch_cimd(client_id)
                    if refreshed is not None:
                        return refreshed
            return _client_from_row(row)
        if client_id.startswith("https://"):
            return await _fetch_cimd(client_id)
        return None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        await agent_access.upsert_client(
            client_info.client_id,
            client_secret=client_info.client_secret,
            client_name=client_info.client_name or "",
            client_uri=str(client_info.client_uri) if client_info.client_uri else "",
            redirect_uris=[str(u) for u in client_info.redirect_uris or []],
            grant_types=list(client_info.grant_types),
            response_types=list(client_info.response_types),
            token_endpoint_auth_method=client_info.token_endpoint_auth_method or "none",
            scope=client_info.scope or " ".join(agent_access.SCOPES),
            source="dcr",
            metadata=json.loads(client_info.model_dump_json(exclude={"client_secret"})),
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        settings = get_settings()
        if params.resource and params.resource.rstrip("/") != settings.mcp_public_url:
            raise AuthorizeError(
                error="invalid_target",
                error_description=f"This server issues tokens for {settings.mcp_public_url} only.",
            )
        scopes = params.scopes or list(agent_access.SCOPES)
        request = {
            "client_id": client.client_id,
            "client_name": client.client_name or "",
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "scopes": scopes,
            "code_challenge": params.code_challenge,
            "resource": params.resource,
            "state": params.state,
            "issued_at": time.time(),
        }
        # Signed and encrypted, like the Gmail OAuth state: the SPA cannot forge a request
        # and the ten-minute TTL keeps a captured URL from staying usable.
        query = urlencode({"request": encrypt(json.dumps(request))})
        return f"{settings.web_url}/connect/authorize?{query}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> OkomAuthorizationCode | None:
        row = await agent_access.peek_code(authorization_code)
        if row is None or row["client_id"] != client.client_id:
            return None
        expires: datetime = row["expires_at"]
        return OkomAuthorizationCode(
            code=authorization_code,
            scopes=list(row["scopes"] or []),
            expires_at=expires.timestamp(),
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=AnyUrl(row["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(row["redirect_uri_provided_explicitly"]),
            resource=row.get("resource"),
            subject=str(row["user_id"]),
            grant_id=str(row["grant_id"]),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: OkomAuthorizationCode
    ) -> OAuthToken:
        if not await agent_access.consume_code(authorization_code.code):
            raise TokenError(
                error="invalid_grant", error_description="authorization code was already used"
            )
        issued = await agent_access.issue_tokens(
            authorization_code.grant_id, resource=authorization_code.resource
        )
        return OAuthToken(
            access_token=issued["access_token"],
            token_type="Bearer",
            expires_in=issued["expires_in"],
            scope=" ".join(authorization_code.scopes),
            refresh_token=issued["refresh_token"],
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = await agent_access.resolve_refresh_token(refresh_token)
        if row is None or row["client_id"] != client.client_id:
            return None
        expires: datetime = row["expires_at"]
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=list(row["scopes"] or []),
            expires_at=int(expires.timestamp()),
            resource=row.get("resource"),
            subject=str(row["user_id"]),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        granted = set(refresh_token.scopes)
        if scopes and not set(scopes).issubset(granted):
            raise TokenError(
                error="invalid_scope", error_description="cannot widen a grant on refresh"
            )
        issued = await agent_access.rotate_refresh_token(
            refresh_token.token, resource=refresh_token.resource
        )
        if issued is None:
            raise TokenError(
                error="invalid_grant", error_description="refresh token is no longer valid"
            )
        return OAuthToken(
            access_token=issued["access_token"],
            token_type="Bearer",
            expires_in=issued["expires_in"],
            scope=" ".join(scopes or refresh_token.scopes),
            refresh_token=issued["refresh_token"],
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = await agent_access.resolve_access_token(token)
        if row is None:
            return None
        expires: datetime = row["expires_at"]
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=list(row["scopes"] or []),
            expires_at=int(expires.timestamp()),
            resource=row.get("resource"),
            subject=str(row["user_id"]),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await agent_access.revoke_by_token(token.token)

    async def exchange_identity_assertion(self, client: Any, params: Any) -> OAuthToken:
        raise TokenError(
            error="unsupported_grant_type",
            error_description="The JWT bearer grant is not supported by this authorization server",
        )


# ─── Consent: the SPA posts the person's decision here ───────────────────────


def read_consent_request(signed: str) -> dict[str, Any]:
    try:
        raw = decrypt_within(signed, ttl_seconds=CONSENT_TTL_SECONDS)
    except InvalidToken as exc:
        raise ValidationError(
            "That connection request has expired or is not valid. Start again from the app "
            "that asked to connect."
        ) from exc
    return dict(json.loads(raw))


def _with_query(url: str, **params: str | None) -> str:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{query}"


async def decide_consent(
    user_id: str,
    *,
    signed_request: str,
    approve: bool,
    scopes: list[str] | None,
    workspace_id: str | None,
) -> str:
    """Record the decision and return the URL to send the browser to."""
    request = read_consent_request(signed_request)
    settings = get_settings()
    redirect_uri = str(request["redirect_uri"])
    state = request.get("state")

    if not approve:
        return _with_query(
            redirect_uri, error="access_denied", error_description="The user declined.", state=state
        )

    requested = list(request.get("scopes") or agent_access.SCOPES)
    granted = agent_access.validate_scopes(scopes if scopes is not None else requested)
    if not set(granted).issubset(set(requested)):
        raise ValidationError("You can grant less than the client asked for, not more.")

    if workspace_id:
        from core.repositories import workspaces

        await workspaces.require_member(workspace_id, user_id)

    grant = await agent_access.create_grant(
        user_id, client_id=request["client_id"], scopes=granted, workspace_id=workspace_id
    )
    code = await agent_access.create_code(
        grant["id"],
        code_challenge=request["code_challenge"],
        redirect_uri=redirect_uri,
        redirect_uri_provided_explicitly=bool(
            request.get("redirect_uri_provided_explicitly", True)
        ),
        resource=request.get("resource"),
    )
    # RFC 9207: name the issuer in the response so a client talking to several servers
    # cannot be handed a code by the wrong one.
    return _with_query(redirect_uri, code=code, state=state, iss=settings.issuer_url)


# ─── Routes ──────────────────────────────────────────────────────────────────

AUTHORIZE_PATH = "/oauth/authorize"
TOKEN_PATH = "/oauth/token"
REGISTER_PATH = "/oauth/register"
REVOKE_PATH = "/oauth/revoke"


def authorization_server_metadata() -> OAuthMetadata:
    settings = get_settings()
    issuer = settings.issuer_url
    return OAuthMetadata(
        issuer=AnyHttpUrl(issuer),
        authorization_endpoint=AnyHttpUrl(issuer + AUTHORIZE_PATH),
        token_endpoint=AnyHttpUrl(issuer + TOKEN_PATH),
        registration_endpoint=AnyHttpUrl(issuer + REGISTER_PATH),
        revocation_endpoint=AnyHttpUrl(issuer + REVOKE_PATH),
        scopes_supported=list(agent_access.SCOPES),
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        token_endpoint_auth_methods_supported=AUTH_METHODS,
        revocation_endpoint_auth_methods_supported=AUTH_METHODS,
        code_challenge_methods_supported=["S256"],
        client_id_metadata_document_supported=True,
        authorization_response_iss_parameter_supported=True,
        service_documentation=AnyHttpUrl("https://okom.ai/#agents"),
    )


def protected_resource_metadata() -> ProtectedResourceMetadata:
    settings = get_settings()
    return ProtectedResourceMetadata(
        resource=AnyHttpUrl(settings.mcp_public_url),
        authorization_servers=[AnyHttpUrl(settings.issuer_url)],
        # The full set, so a client asks for everything and the person trims it on the
        # consent screen. The transport itself only insists on okom:read.
        scopes_supported=list(agent_access.SCOPES),
        resource_name="Okom",
        resource_documentation=AnyHttpUrl("https://okom.ai/#agents"),
    )


class _RateLimit:
    """A small per-IP budget for the endpoints an anonymous client can hit.

    In-process, so it is per replica; the goal is to keep a loop from filling the clients
    table or brute-forcing codes, not to be a metering system.
    """

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window = window_seconds
        self.hits: dict[str, list[float]] = defaultdict(list)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        recent = [t for t in self.hits[key] if now - t < self.window]
        self.hits[key] = recent
        if len(recent) >= self.limit:
            return False
        recent.append(now)
        return True


def _rate_limited(app: ASGIApp, limiter: _RateLimit) -> ASGIApp:
    async def guarded(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            forwarded = headers.get(b"x-forwarded-for", b"").decode().split(",")[0].strip()
            client = scope.get("client") or ("", 0)
            key = forwarded or str(client[0])
            if not limiter.allow(key):
                response = JSONResponse(
                    {"error": "slow_down", "error_description": "Too many requests."},
                    status_code=429,
                    headers={"Retry-After": str(limiter.window)},
                )
                await response(scope, receive, send)
                return
        await app(scope, receive, send)

    return guarded


def _cors(app: ASGIApp, methods: list[str]) -> ASGIApp:
    # The token, registration and metadata endpoints are hit by browser-based clients
    # (MCP Inspector, Claude.ai's web app); the authorize endpoint is a redirect target.
    return CORSMiddleware(app=app, allow_origins="*", allow_methods=methods, allow_headers=["*"])


def oauth_routes() -> list[Route]:
    """Everything an MCP client needs to obtain a token, at the paths the metadata names."""
    provider = OkomAuthorizationServerProvider()
    authenticator = ClientAuthenticator(provider)
    registration = RegistrationHandler(
        provider,
        options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=list(agent_access.SCOPES),
            default_scopes=list(agent_access.SCOPES),
        ),
    )
    token = TokenHandler(provider, authenticator)
    revocation = RevocationHandler(provider, authenticator)
    register_limit = _RateLimit(limit=20, window_seconds=3600)
    token_limit = _RateLimit(limit=120, window_seconds=60)

    async def metadata_handler(request: Request) -> Response:
        return await MetadataHandler(authorization_server_metadata()).handle(request)

    async def resource_handler(request: Request) -> Response:
        handler = ProtectedResourceMetadataHandler(protected_resource_metadata())
        return await handler.handle(request)

    return [
        Route(
            "/.well-known/oauth-authorization-server",
            endpoint=_cors(request_response(metadata_handler), ["GET", "OPTIONS"]),
            methods=["GET", "OPTIONS"],
        ),
        Route(
            "/.well-known/oauth-protected-resource/mcp",
            endpoint=_cors(request_response(resource_handler), ["GET", "OPTIONS"]),
            methods=["GET", "OPTIONS"],
        ),
        # The bare path, for a client that does not know to append the resource's own
        # path component (RFC 9728 §3.1). The MCP server is the only protected resource
        # this origin has, so the default metadata is the same document.
        Route(
            "/.well-known/oauth-protected-resource",
            endpoint=_cors(request_response(resource_handler), ["GET", "OPTIONS"]),
            methods=["GET", "OPTIONS"],
        ),
        # A bare function here: Starlette wraps it itself. Handing it an already-wrapped
        # ASGI app makes Starlette wrap it again and call it with one argument.
        Route(
            AUTHORIZE_PATH,
            endpoint=AuthorizationHandler(provider).handle,
            methods=["GET", "POST"],
        ),
        Route(
            TOKEN_PATH,
            endpoint=_cors(
                _rate_limited(request_response(token.handle), token_limit), ["POST", "OPTIONS"]
            ),
            methods=["POST", "OPTIONS"],
        ),
        Route(
            REGISTER_PATH,
            endpoint=_cors(
                _rate_limited(request_response(registration.handle), register_limit),
                ["POST", "OPTIONS"],
            ),
            methods=["POST", "OPTIONS"],
        ),
        Route(
            REVOKE_PATH,
            endpoint=_cors(request_response(revocation.handle), ["POST", "OPTIONS"]),
            methods=["POST", "OPTIONS"],
        ),
    ]


__all__ = [
    "Forbidden",
    "OkomAuthorizationServerProvider",
    "authorization_server_metadata",
    "decide_consent",
    "oauth_routes",
    "protected_resource_metadata",
    "read_consent_request",
]
