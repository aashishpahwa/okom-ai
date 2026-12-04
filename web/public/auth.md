# auth.md

Okom is an MCP server at `https://okom.ai/mcp`. This file describes how an agent
authenticates to it. Okom is its own OAuth 2.1 authorization server; there is no
third-party identity provider in this flow.

## Discover

Fetch `https://okom.ai/.well-known/oauth-authorization-server` (RFC 8414) for the
authorization, token and registration endpoints, or
`https://okom.ai/.well-known/oauth-protected-resource` (RFC 9728) for the resource
metadata — both name this same authorization server as the issuer.

## Pick a method

- Have an interactive user who can approve a consent screen → **OAuth 2.1**.
- Running unattended, or the user already has a token from Settings → **personal access
  token**.

## Register

### OAuth 2.1

Dynamic Client Registration (RFC 7591) and Client ID Metadata Documents are both
accepted, so most MCP clients need no manual setup:

```http
POST /oauth/register HTTP/1.1
Content-Type: application/json

{
  "redirect_uris": ["http://localhost:PORT/callback"],
  "client_name": "your-client"
}
```

Loopback redirect URIs match on any port, per RFC 8252.

### Personal access token

A person mints a token in the app at Settings › Connections and hands it to the agent
directly as `okom_pat_...`. There is no registration call for this path.

## Authorize (OAuth 2.1 only)

Send the user to `/oauth/authorize` with PKCE (`S256`) and the scopes you need; Okom's
own SPA renders the consent screen. On approval you get an authorization code at your
redirect URI, which you exchange at `/oauth/token`:

```http
POST /oauth/token HTTP/1.1
Content-Type: application/x-www-form-urlencoded

grant_type=authorization_code&code=<code>&code_verifier=<verifier>&redirect_uri=<redirect_uri>
```

Refresh tokens rotate on use; exchange with `grant_type=refresh_token`.

## Scopes

| Scope | Grants |
|---|---|
| `okom:read` | Read campaigns, leads, replies, stats and credits. Never spends. |
| `okom:write` | Everything `okom:read` can, plus create and edit campaigns, run research and spend credits. Never puts mail on the wire. |
| `okom:send` | Everything above, plus start sending and restart a sequence — the one irreversible step. |

The MCP transport itself only requires `okom:read`; each tool enforces its own floor and
returns a scope error naming what it needed.

## Use the access token

Present it as `Authorization: Bearer <access_token>` on every request to `/mcp`, whether
it is an OAuth access token or a `okom_pat_...` personal access token — both are accepted
at the same header. Re-authorize or mint a new token when it expires or is revoked.

## Errors

A tool call refused for a missing scope returns a normal MCP tool error naming the scope
it needed, not an HTTP-level failure. A malformed or expired token gets a `401` with a
`WWW-Authenticate` header naming this resource's protected-resource metadata.

## Revocation

Revoke an OAuth token at `/oauth/revoke`. A person can revoke either kind of credential
from Settings › Connections in one click; every call it made is on the same page as a
log of which tool ran and what it cost.
