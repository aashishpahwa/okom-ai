"""Request authentication against Better Auth.

Better Auth (managed by Neon) issues JWTs signed with a key published at its JWKS endpoint.
We verify signatures locally against that key set rather than calling the auth service on
every request: an auth round-trip per API call would put another network hop in front of
everything, and JWKS is cacheable.

The verified token is then mapped to a row in `app_users` — our own identity mirror — so
the rest of the system deals in a uuid we own rather than a provider-specific string.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
import structlog
from fastapi import Depends, Header, Request
from jwt import PyJWKSet
from jwt.exceptions import PyJWKError, PyJWKSetError

from core import db
from core.config import get_settings
from core.errors import Forbidden, Unauthorized
from core.repositories import admins

log = structlog.get_logger(__name__)

_jwks_cache: dict[str, Any] = {"keys": None, "fetched_at": 0.0}


@dataclass(slots=True)
class CurrentUser:
    id: str  # app_users.id — the uuid the rest of the system uses
    auth_user_id: str
    email: str
    name: str = ""
    # Operator of the closed beta. Read from the identity mirror on every request rather
    # than carried in the token: revoking it must take effect now, not at the next login.
    is_admin: bool = False


async def _get_jwks(force_refresh: bool = False) -> dict[str, Any]:
    settings = get_settings()
    url = settings.jwks_url
    if not url:
        raise Unauthorized("Auth is not configured (BETTER_AUTH_URL is unset).")

    age = time.monotonic() - float(_jwks_cache["fetched_at"])
    if not force_refresh and _jwks_cache["keys"] and age < settings.jwks_cache_seconds:
        return _jwks_cache["keys"]

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            keys = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        # Serve a stale key set rather than locking every user out over a blip in the auth
        # service. Keys rotate on the order of weeks; outages last minutes.
        if _jwks_cache["keys"]:
            log.warning("auth.jwks_refresh_failed_using_cache", error=str(exc))
            return _jwks_cache["keys"]
        raise Unauthorized(f"Could not fetch signing keys: {exc}") from exc

    _jwks_cache["keys"] = keys
    _jwks_cache["fetched_at"] = time.monotonic()
    return keys


def _signing_key(jwks: dict[str, Any], token: str) -> Any:
    """Pick the key the token names in its `kid` header.

    PyJWT rather than python-jose because Neon Auth signs with Ed25519 (`kty: OKP`), and
    python-jose supports no EdDSA algorithm at all -- it raises "Unable to find an
    algorithm for key" before signature checking is even attempted.
    """
    try:
        key_set = PyJWKSet.from_dict(jwks)
    except (PyJWKSetError, PyJWKError, AttributeError, TypeError) as exc:
        raise Unauthorized(f"Malformed signing key set: {exc}") from exc

    kid = jwt.get_unverified_header(token).get("kid")
    for key in key_set.keys:
        if kid is None or key.key_id == kid:
            return key.key
    raise Unauthorized("Token was signed with an unknown key.")


async def verify_token(token: str) -> dict[str, Any]:
    settings = get_settings()
    options: Any = {
        "verify_aud": bool(settings.better_auth_audience),
        "verify_iss": bool(settings.better_auth_issuer),
    }

    for attempt in range(2):
        jwks = await _get_jwks(force_refresh=attempt == 1)
        try:
            key = _signing_key(jwks, token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=["RS256", "ES256", "EdDSA"],
                audience=settings.better_auth_audience or None,
                issuer=settings.better_auth_issuer or None,
                options=options,
            )
            return claims
        except Unauthorized:
            # An unknown kid on the first pass usually means the key rotated; refresh and
            # retry once before rejecting the caller.
            if attempt == 0:
                continue
            raise
        except jwt.InvalidSignatureError as exc:
            if attempt == 0:
                continue
            raise Unauthorized(f"Invalid session token: {exc}") from exc
        except jwt.PyJWTError as exc:
            # Expired, bad audience, malformed -- refreshing keys cannot fix any of these.
            # Caught as one family so a library error surfaces as 401, never as a 500 with
            # no CORS headers attached.
            raise Unauthorized(f"Invalid session token: {exc}") from exc

    raise Unauthorized("Invalid session token.")


async def sync_user(
    auth_user_id: str, email: str, name: str = "", image_url: str = ""
) -> tuple[str, bool]:
    """Upsert the identity mirror and return our app_users.id and whether it is an admin.

    Read the flag in a separate statement after the upsert. A SELECT scanning app_users
    cannot see a row inserted by a function in that same statement's WHERE predicate.

    ADMIN_EMAILS is applied here rather than at grant time so a listed address becomes an
    operator by signing in, with no shell on the box. It only ever grants: an address
    dropped from the variable keeps a flag it already has, which is why revoking is still
    `scripts/admin.py revoke`.
    """
    bootstrap_admin = email.strip().lower() in get_settings().admin_email_list
    async with db.transaction() as conn:
        user_id = await conn.fetchval(
            "SELECT sync_auth_user($1, $2, $3, $4)", auth_user_id, email, name, image_url
        )
        if bootstrap_admin:
            flipped = await conn.execute(
                "UPDATE app_users SET is_admin = true, updated_at = now() "
                "WHERE id = $1 AND NOT is_admin",
                user_id,
            )
            # The flag just landed: have the worker grant today's credits now, so the new
            # operator does not spend their first hour looking at "running low".
            if flipped == "UPDATE 1":
                await admins.request_grant_now(conn)
        row = await conn.fetchrow("SELECT id, is_admin FROM app_users WHERE id = $1", user_id)
    if row is None:  # pragma: no cover - sync_auth_user always upserts a row
        raise Unauthorized("Could not resolve the signed-in account.")
    return str(row["id"]), bool(row["is_admin"])


async def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    x_dev_user: str | None = Header(default=None),
) -> CurrentUser:
    """FastAPI dependency resolving the caller to an app user."""
    settings = get_settings()

    # Local development without running the auth service. Guarded twice: the setting must
    # be on, and config refuses to construct with it on in production.
    if settings.auth_dev_mode and x_dev_user:
        email = x_dev_user if "@" in x_dev_user else f"{x_dev_user}@dev.local"
        user_id, is_admin = await sync_user(f"dev_{x_dev_user}", email, name="Dev User")
        return CurrentUser(
            id=user_id, auth_user_id=f"dev_{x_dev_user}", email=email, is_admin=is_admin
        )

    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        # Better Auth's browser client uses a cookie; accept it so the SPA does not have to
        # extract and re-attach the token by hand.
        token = request.cookies.get("better-auth.session_token", "")
    if not token:
        raise Unauthorized("Not signed in.")

    claims = await verify_token(token)

    auth_user_id = str(claims.get("sub") or "")
    email = str(claims.get("email") or "")
    if not auth_user_id:
        raise Unauthorized("Session token has no subject claim.")
    if not email:
        raise Unauthorized("Session token has no email claim.")

    user_id, is_admin = await sync_user(
        auth_user_id,
        email,
        name=str(claims.get("name") or ""),
        image_url=str(claims.get("picture") or claims.get("image") or ""),
    )
    return CurrentUser(
        id=user_id,
        auth_user_id=auth_user_id,
        email=email,
        name=str(claims.get("name") or ""),
        is_admin=is_admin,
    )


async def get_admin_user(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """A caller who may operate the closed beta.

    Forbidden rather than NotFound: hiding the route's existence buys nothing here, since
    the console is linked from the product for the people who have it.
    """
    if not user.is_admin:
        raise Forbidden("This account is not an operator.")
    return user


CurrentUserDep = Depends(get_current_user)
