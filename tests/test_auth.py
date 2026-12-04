"""Token verification against a Better Auth-shaped JWKS.

This module exists because its absence is why the EdDSA bug shipped: test_api.py's
docstring has always claimed "token verification itself is covered separately in
test_auth.py", and that file did not exist. Every API test used AUTH_DEV_MODE and the
X-Dev-User header, so the real verification path was never executed.

Neon Auth signs with Ed25519 (`kty: OKP`, `alg: EdDSA`). python-jose supports no EdDSA
algorithm at all, so every authenticated request raised JWKError and surfaced as a 500.

No database and no network: the JWKS fetch is stubbed.
"""

from __future__ import annotations

import base64
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.errors import Unauthorized
from tests.conftest import requires_db


@requires_db
@pytest.mark.parametrize("existing_user", [False, True])
async def test_unseen_identity_resolves_on_first_call(clean_db: None, existing_user: bool) -> None:
    from api.auth import sync_user
    from core import db

    if existing_user:
        await db.fetchval("SELECT sync_auth_user($1, $2)", "existing", "existing@example.test")

    user_id, is_admin = await sync_user("never-seen", "new@example.test", "New User")

    assert user_id
    assert is_admin is False
    assert (
        await db.fetchval("SELECT count(*) FROM app_users WHERE auth_user_id = 'never-seen'") == 1
    )
    assert await sync_user("never-seen", "new@example.test") == (user_id, False)
    await db.execute("UPDATE app_users SET is_admin = true WHERE id = $1", user_id)
    assert await sync_user("never-seen", "new@example.test") == (user_id, True)
    await db.execute("UPDATE app_users SET is_admin = false WHERE id = $1", user_id)
    assert await sync_user("never-seen", "new@example.test") == (user_id, False)


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture
def ed25519_keypair() -> tuple[Ed25519PrivateKey, dict[str, Any]]:
    """A private key plus the JWKS entry Neon Auth would publish for it."""
    from cryptography.hazmat.primitives import serialization

    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    jwks = {
        "keys": [
            {"alg": "EdDSA", "crv": "Ed25519", "kty": "OKP", "x": _b64u(raw), "kid": "test-kid"}
        ]
    }
    return private, jwks


def _token(private: Ed25519PrivateKey, kid: str = "test-kid", **claims: Any) -> str:
    payload = {"sub": "auth_user_1", "exp": int(time.time()) + 300, **claims}
    return jwt.encode(payload, private, algorithm="EdDSA", headers={"kid": kid})


@pytest.fixture
def stub_jwks(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Serve a fixed key set instead of calling the auth service."""

    def _install(jwks: dict[str, Any]) -> None:
        from api import auth

        async def fake_get_jwks(force_refresh: bool = False) -> dict[str, Any]:
            return jwks

        monkeypatch.setattr(auth, "_get_jwks", fake_get_jwks)
        monkeypatch.setenv("BETTER_AUTH_URL", "https://auth.example.test/auth")
        from core.config import get_settings

        get_settings.cache_clear()

    yield _install

    from core.config import get_settings

    get_settings.cache_clear()


async def test_ed25519_token_is_accepted(ed25519_keypair, stub_jwks) -> None:  # noqa: ANN001
    """The regression: Neon Auth's EdDSA signature must verify."""
    from api.auth import verify_token

    private, jwks = ed25519_keypair
    stub_jwks(jwks)

    claims = await verify_token(_token(private))

    assert claims["sub"] == "auth_user_1"


async def test_expired_token_is_rejected_as_unauthorized(ed25519_keypair, stub_jwks) -> None:  # noqa: ANN001
    """Expiry must surface as 401, not as an unhandled 500."""
    from api.auth import verify_token

    private, jwks = ed25519_keypair
    stub_jwks(jwks)

    with pytest.raises(Unauthorized):
        await verify_token(_token(private, exp=int(time.time()) - 10))


async def test_signature_from_another_key_is_rejected(ed25519_keypair, stub_jwks) -> None:  # noqa: ANN001
    from api.auth import verify_token

    _private, jwks = ed25519_keypair
    stub_jwks(jwks)
    attacker = Ed25519PrivateKey.generate()

    with pytest.raises(Unauthorized):
        await verify_token(_token(attacker))


async def test_unknown_kid_is_rejected(ed25519_keypair, stub_jwks) -> None:  # noqa: ANN001
    from api.auth import verify_token

    private, jwks = ed25519_keypair
    stub_jwks(jwks)

    with pytest.raises(Unauthorized):
        await verify_token(_token(private, kid="not-a-real-kid"))


async def test_malformed_key_set_raises_unauthorized_not_500(stub_jwks) -> None:  # noqa: ANN001
    """A broken JWKS must not escape as an unhandled exception.

    This is the second half of the original bug: python-jose raised JWKError, which is a
    sibling of JWTError rather than a subclass, so the `except JWTError` never caught it.
    The request 500'd and CORS headers were never attached, making the browser report a
    CORS failure instead of an auth failure.
    """
    from api.auth import verify_token

    stub_jwks({"keys": [{"kty": "nonsense"}]})

    with pytest.raises(Unauthorized):
        await verify_token("not.a.token")
