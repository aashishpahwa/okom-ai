"""Credentials for agents: personal access tokens, OAuth grants, and the audit trail.

Two doors into the MCP server, one table each for what they hold:

- A **personal access token** is minted by a person in Settings and pasted into a CLI or a
  config file. It is shown once and stored as a hash.
- An **OAuth grant** is what an MCP client (Claude.ai, Claude Code, Codex) obtains when the
  person approves it on the consent screen. Okom is the authorization server; the codes
  and tokens it issues live here, hashed.

Nothing in this module returns a hash, and nothing returns a raw token except the one
function that mints it. `resolve_*` functions answer "who is this, and what may they do"
for the verifier in `api/mcp/auth.py`, and they bump `last_used_at` as a side effect so the
Settings list can say when Claude was last here.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from core import db
from core.errors import NotFound, ValidationError
from core.security import decrypt, encrypt

SCOPE_READ = "okom:read"
SCOPE_WRITE = "okom:write"
SCOPE_SEND = "okom:send"
SCOPES: tuple[str, ...] = (SCOPE_READ, SCOPE_WRITE, SCOPE_SEND)

SCOPE_DESCRIPTIONS: dict[str, str] = {
    SCOPE_READ: "Read campaigns, leads, replies, stats and credits. Never spends.",
    SCOPE_WRITE: (
        "Create and plan campaigns, run research, resolve approvals and edit settings. "
        "Spends credits, but nothing leaves the building."
    ),
    SCOPE_SEND: (
        "Start sending, restart a sequence and approve reply drafts. Puts mail on the wire."
    ),
}

PAT_PREFIX = "okom_pat_"
PAT_DEFAULT_DAYS = 90

ACCESS_TOKEN_TTL_SECONDS = 3600
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600
AUTHORIZATION_CODE_TTL_SECONDS = 60


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def validate_scopes(scopes: list[str]) -> list[str]:
    unknown = sorted(set(scopes) - set(SCOPES))
    if unknown:
        raise ValidationError(f"Unknown scope: {', '.join(unknown)}.")
    if SCOPE_READ not in scopes:
        # Every credential can at least look: a write-only token would fail its first
        # whoami and confuse whoever pasted it.
        scopes = [SCOPE_READ, *scopes]
    return [s for s in SCOPES if s in scopes]


def _clean(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in ("id", "user_id", "workspace_id", "grant_id"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    out.pop("token_hash", None)
    out.pop("client_secret_encrypted", None)
    out.pop("code_hash", None)
    return out


# ─── Personal access tokens ──────────────────────────────────────────────────


async def create_pat(
    user_id: str,
    *,
    name: str,
    scopes: list[str],
    workspace_id: str | None = None,
    expires_in_days: int | None = PAT_DEFAULT_DAYS,
) -> dict[str, Any]:
    """Mint a token. The returned dict carries `token` exactly once; it is never stored."""
    name = name.strip()
    if not name:
        raise ValidationError("Give the token a name so you can recognise it later.")
    raw = PAT_PREFIX + secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
    row = await db.fetchrow(
        """
        INSERT INTO personal_access_tokens
            (user_id, name, token_hash, prefix, scopes, workspace_id, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING *
        """,
        user_id,
        name,
        hash_token(raw),
        raw[: len(PAT_PREFIX) + 6],
        validate_scopes(scopes),
        workspace_id,
        expires_at,
    )
    assert row is not None  # noqa: S101 - INSERT ... RETURNING always yields a row
    out = _clean(row)
    out["token"] = raw
    return out


async def list_pats(user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT t.*, w.name AS workspace_name
          FROM personal_access_tokens t
          LEFT JOIN workspaces w ON w.id = t.workspace_id
         WHERE t.user_id = $1 AND t.revoked_at IS NULL
         ORDER BY t.created_at DESC
        """,
        user_id,
    )
    return [_clean(r) for r in rows]


async def revoke_pat(user_id: str, pat_id: str) -> None:
    result = await db.execute(
        "UPDATE personal_access_tokens SET revoked_at = now()"
        " WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL",
        pat_id,
        user_id,
    )
    if result == "UPDATE 0":
        raise NotFound("Token not found.")


async def resolve_pat(raw: str) -> dict[str, Any] | None:
    """The user and scopes behind a live token, or None. Touches last_used_at."""
    row = await db.fetchrow(
        """
        UPDATE personal_access_tokens t
           SET last_used_at = now()
          FROM app_users u
         WHERE t.token_hash = $1
           AND t.revoked_at IS NULL
           AND (t.expires_at IS NULL OR t.expires_at > now())
           AND u.id = t.user_id
        RETURNING t.id, t.user_id, t.name, t.scopes, t.workspace_id, t.expires_at,
                  u.email, u.name AS user_name, u.auth_user_id
        """,
        hash_token(raw),
    )
    return _clean(row) if row else None


# ─── OAuth clients ───────────────────────────────────────────────────────────


async def upsert_client(
    client_id: str,
    *,
    client_secret: str | None,
    client_name: str,
    client_uri: str,
    redirect_uris: list[str],
    grant_types: list[str],
    response_types: list[str],
    token_endpoint_auth_method: str,
    scope: str,
    source: str,
    metadata: dict[str, Any],
) -> None:
    import json

    await db.execute(
        """
        INSERT INTO oauth_clients
            (client_id, client_secret_encrypted, client_name, client_uri, redirect_uris,
             grant_types, response_types, token_endpoint_auth_method, scope, source, metadata)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb)
        ON CONFLICT (client_id) DO UPDATE SET
            client_secret_encrypted = EXCLUDED.client_secret_encrypted,
            client_name = EXCLUDED.client_name,
            client_uri = EXCLUDED.client_uri,
            redirect_uris = EXCLUDED.redirect_uris,
            grant_types = EXCLUDED.grant_types,
            response_types = EXCLUDED.response_types,
            token_endpoint_auth_method = EXCLUDED.token_endpoint_auth_method,
            scope = EXCLUDED.scope,
            source = EXCLUDED.source,
            metadata = EXCLUDED.metadata
        """,
        client_id,
        encrypt(client_secret) if client_secret else "",
        client_name,
        client_uri,
        redirect_uris,
        grant_types,
        response_types,
        token_endpoint_auth_method,
        scope,
        source,
        json.dumps(metadata),
    )


async def get_client(client_id: str) -> dict[str, Any] | None:
    """The client record with its secret in the clear, for the token endpoint only."""
    row = await db.fetchrow("SELECT * FROM oauth_clients WHERE client_id = $1", client_id)
    if row is None:
        return None
    out = dict(row)
    encrypted = out.pop("client_secret_encrypted", "")
    out["client_secret"] = decrypt(encrypted) if encrypted else None
    return out


async def prune_unused_clients(older_than_days: int = 30) -> int:
    """Registrations nobody ever consented to are noise; drop them after a month."""
    result = await db.execute(
        """
        DELETE FROM oauth_clients c
         WHERE c.created_at < now() - make_interval(days => $1)
           AND c.last_used_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id = c.client_id)
        """,
        older_than_days,
    )
    return int(result.split()[-1])


# ─── Grants ──────────────────────────────────────────────────────────────────


async def create_grant(
    user_id: str,
    *,
    client_id: str,
    scopes: list[str],
    workspace_id: str | None,
) -> dict[str, Any]:
    row = await db.fetchrow(
        """
        INSERT INTO oauth_grants (user_id, client_id, scopes, workspace_id)
        VALUES ($1, $2, $3, $4)
        RETURNING *
        """,
        user_id,
        client_id,
        validate_scopes(scopes),
        workspace_id,
    )
    assert row is not None  # noqa: S101
    await db.execute(
        "UPDATE oauth_clients SET last_used_at = now() WHERE client_id = $1", client_id
    )
    return _clean(row)


async def get_grant(grant_id: str) -> dict[str, Any] | None:
    row = await db.fetchrow("SELECT * FROM oauth_grants WHERE id = $1", grant_id)
    return _clean(row) if row else None


async def list_grants(user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT g.*, c.client_name, c.client_uri, c.source AS client_source,
               w.name AS workspace_name
          FROM oauth_grants g
          JOIN oauth_clients c ON c.client_id = g.client_id
          LEFT JOIN workspaces w ON w.id = g.workspace_id
         WHERE g.user_id = $1 AND g.revoked_at IS NULL
         ORDER BY g.created_at DESC
        """,
        user_id,
    )
    return [_clean(r) for r in rows]


async def revoke_grant(user_id: str, grant_id: str) -> None:
    """Revoking a grant kills every token under it, access and refresh alike."""
    async with db.transaction() as conn:
        result = await conn.execute(
            "UPDATE oauth_grants SET revoked_at = now()"
            " WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL",
            grant_id,
            user_id,
        )
        if result == "UPDATE 0":
            raise NotFound("Connection not found.")
        await conn.execute(
            "UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = $1 AND revoked_at IS NULL",
            grant_id,
        )


# ─── Authorization codes ─────────────────────────────────────────────────────


async def create_code(
    grant_id: str,
    *,
    code_challenge: str,
    redirect_uri: str,
    redirect_uri_provided_explicitly: bool,
    resource: str | None,
) -> str:
    """Mint a single-use code with at least 256 bits of entropy. Returns the raw code."""
    raw = secrets.token_urlsafe(32)
    await db.execute(
        """
        INSERT INTO oauth_authorization_codes
            (code_hash, grant_id, code_challenge, redirect_uri,
             redirect_uri_provided_explicitly, resource, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6, now() + make_interval(secs => $7))
        """,
        hash_token(raw),
        grant_id,
        code_challenge,
        redirect_uri,
        redirect_uri_provided_explicitly,
        resource,
        AUTHORIZATION_CODE_TTL_SECONDS,
    )
    return raw


async def peek_code(raw: str) -> dict[str, Any] | None:
    """The code and its grant, without consuming it. The token handler checks PKCE first."""
    row = await db.fetchrow(
        """
        SELECT c.*, g.client_id, g.scopes, g.user_id, g.revoked_at AS grant_revoked_at
          FROM oauth_authorization_codes c
          JOIN oauth_grants g ON g.id = c.grant_id
         WHERE c.code_hash = $1 AND c.used_at IS NULL
        """,
        hash_token(raw),
    )
    if row is None or row["grant_revoked_at"] is not None:
        return None
    return _clean(row)


async def consume_code(raw: str) -> bool:
    """Mark a code used. False when it was already used or has expired."""
    result = await db.execute(
        "UPDATE oauth_authorization_codes SET used_at = now()"
        " WHERE code_hash = $1 AND used_at IS NULL AND expires_at > now()",
        hash_token(raw),
    )
    return result != "UPDATE 0"


# ─── Access and refresh tokens ───────────────────────────────────────────────


async def issue_tokens(grant_id: str, *, resource: str | None) -> dict[str, Any]:
    """A fresh access + refresh pair for a grant. Raw tokens are returned, hashes stored."""
    access = secrets.token_urlsafe(32)
    refresh = secrets.token_urlsafe(32)
    async with db.transaction() as conn:
        await conn.execute(
            """
            INSERT INTO oauth_tokens (token_hash, grant_id, kind, resource, expires_at)
            VALUES ($1, $2, 'access', $3, now() + make_interval(secs => $4)),
                   ($5, $2, 'refresh', $3, now() + make_interval(secs => $6))
            """,
            hash_token(access),
            grant_id,
            resource,
            ACCESS_TOKEN_TTL_SECONDS,
            hash_token(refresh),
            REFRESH_TOKEN_TTL_SECONDS,
        )
        await conn.execute("UPDATE oauth_grants SET last_used_at = now() WHERE id = $1", grant_id)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_in": ACCESS_TOKEN_TTL_SECONDS,
    }


async def _resolve_token(raw: str, kind: str, *, touch: bool) -> dict[str, Any] | None:
    row = await db.fetchrow(
        """
        SELECT t.token_hash, t.grant_id, t.resource, t.expires_at,
               g.client_id, g.scopes, g.user_id, g.workspace_id,
               c.client_name,
               u.email, u.name AS user_name, u.auth_user_id
          FROM oauth_tokens t
          JOIN oauth_grants g ON g.id = t.grant_id
          JOIN oauth_clients c ON c.client_id = g.client_id
          JOIN app_users u ON u.id = g.user_id
         WHERE t.token_hash = $1 AND t.kind = $2
           AND t.revoked_at IS NULL AND t.expires_at > now()
           AND g.revoked_at IS NULL
        """,
        hash_token(raw),
        kind,
    )
    if row is None:
        return None
    if touch:
        await db.execute(
            "UPDATE oauth_grants SET last_used_at = now() WHERE id = $1", row["grant_id"]
        )
    return _clean(row)


async def resolve_access_token(raw: str) -> dict[str, Any] | None:
    return await _resolve_token(raw, "access", touch=True)


async def resolve_refresh_token(raw: str) -> dict[str, Any] | None:
    return await _resolve_token(raw, "refresh", touch=False)


async def rotate_refresh_token(raw_refresh: str, *, resource: str | None) -> dict[str, Any] | None:
    """Spend a refresh token for a new pair. The old one dies in the same transaction."""
    current = await resolve_refresh_token(raw_refresh)
    if current is None:
        return None
    async with db.transaction() as conn:
        result = await conn.execute(
            "UPDATE oauth_tokens SET revoked_at = now()"
            " WHERE token_hash = $1 AND kind = 'refresh' AND revoked_at IS NULL",
            hash_token(raw_refresh),
        )
        if result == "UPDATE 0":
            # A concurrent refresh already spent it. Refusing both is the safe answer.
            return None
    return await issue_tokens(current["grant_id"], resource=resource or current.get("resource"))


async def revoke_by_token(raw: str) -> None:
    """RFC 7009: revoking either token revokes the grant it belongs to."""
    grant_id = await db.fetchval(
        "SELECT grant_id FROM oauth_tokens WHERE token_hash = $1", hash_token(raw)
    )
    if grant_id is None:
        return
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE oauth_grants SET revoked_at = now() WHERE id = $1 AND revoked_at IS NULL",
            grant_id,
        )
        await conn.execute(
            "UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = $1 AND revoked_at IS NULL",
            grant_id,
        )


# ─── Audit trail ─────────────────────────────────────────────────────────────

SECRET_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization")


def scrub_args(args: dict[str, Any]) -> dict[str, Any]:
    """Arguments as received, minus anything that looks like a credential."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if any(marker in key.lower() for marker in SECRET_KEYS):
            out[key] = "[redacted]"
        elif isinstance(value, str) and len(value) > 2000:
            out[key] = value[:2000] + "…"
        else:
            out[key] = value
    return out


async def record_action(
    *,
    user_id: str,
    credential: str,
    client_name: str,
    tool: str,
    args: dict[str, Any],
    workspace_id: str | None,
    ok: bool,
    error: str = "",
    credits_spent: int = 0,
    duration_ms: int = 0,
) -> None:
    import json

    await db.execute(
        """
        INSERT INTO agent_actions
            (workspace_id, user_id, credential, client_name, tool, args, ok, error,
             credits_spent, duration_ms)
        VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10)
        """,
        workspace_id,
        user_id,
        credential,
        client_name,
        tool,
        json.dumps(scrub_args(args), default=str),
        ok,
        error[:2000],
        credits_spent,
        duration_ms,
    )


async def list_actions(
    workspace_id: str, *, limit: int = 50, offset: int = 0
) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT a.*, u.email AS user_email, u.name AS user_name
          FROM agent_actions a
          JOIN app_users u ON u.id = a.user_id
         WHERE a.workspace_id = $1
         ORDER BY a.created_at DESC
         LIMIT $2 OFFSET $3
        """,
        workspace_id,
        limit,
        offset,
    )
    return [_clean(r) for r in rows]
