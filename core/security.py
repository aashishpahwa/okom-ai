"""Symmetric encryption for credentials stored at rest.

Mailbox passwords and OAuth refresh tokens are the highest-value secrets this system
holds: a leak lets an attacker send mail as the customer. They are encrypted with a key
that lives only in the environment, so a database dump alone does not disclose them.

The original back-office stored SMTP passwords in a column literally named
`smtp_password_encrypted` and wrote the plaintext into it. This module exists so that
does not happen again.
"""

from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from core.config import get_settings
from core.errors import OutreachError


class EncryptionUnavailable(OutreachError):
    status_code = 500


@lru_cache
def _cipher() -> Fernet:
    key = get_settings().encryption_key
    if not key:
        raise EncryptionUnavailable(
            "ENCRYPTION_KEY is not set. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        )
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise EncryptionUnavailable(f"ENCRYPTION_KEY is not a valid Fernet key: {exc}") from exc


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _cipher().encrypt(plaintext.encode()).decode()


def decrypt_within(ciphertext: str, *, ttl_seconds: int) -> str:
    """Decrypt, refusing a token older than `ttl_seconds`.

    Fernet stamps a timestamp into every token it writes, so a TTL on the way back turns an
    encrypted blob into one that expires by itself. Used for values that travel through a
    browser, such as the OAuth state parameter, where a URL captured from history or a
    proxy log must not stay usable.

    Raises InvalidToken, like Fernet does, because the caller has to tell an expired state
    from a corrupt one to say anything useful to the user.
    """
    return _cipher().decrypt(ciphertext.encode(), ttl=ttl_seconds).decode()


def address_fingerprint(email: str) -> str:
    """A keyed hash of an address, for remembering an outcome without keeping the address.

    `address_outcomes` is shared across every workspace: a mailbox that bounced for one
    customer will bounce for the next. Storing the address there would turn a delivery
    log into a mailing list that no tenant was promised. An HMAC under the deployment's
    key lets the same address be looked up again and nothing else be read from the row.
    A plain hash would not do: business addresses are guessable from a name and a domain,
    and an unkeyed hash of a guessable value is the value.
    """
    key = get_settings().encryption_key
    if not key:
        raise EncryptionUnavailable(
            "ENCRYPTION_KEY is not set, so an address cannot be fingerprinted."
        )
    normalised = email.strip().lower().encode()
    return hmac.new(key.encode(), normalised, hashlib.sha256).hexdigest()


def decrypt(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _cipher().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        # Almost always a rotated or swapped ENCRYPTION_KEY. Say so, because the raw
        # InvalidToken gives an operator nothing to act on.
        raise EncryptionUnavailable(
            "Could not decrypt a stored credential. This usually means ENCRYPTION_KEY "
            "changed since it was written; the affected mailbox must be reconnected."
        ) from exc
