"""Mail-layer logic that needs no database, no network and no credentials.

Sibling to tests/test_llm_providers.py: it runs on a bare checkout, so the guidance a
stuck user sees is covered even where TEST_DATABASE_URL is unset and tests/test_sending.py
skips wholesale.
"""

from __future__ import annotations

from core.mail import smtp


def test_google_failure_names_two_step_verification_first() -> None:
    """The usual cause is not a typo, so a message that only implies one is a dead end."""
    message = smtp.auth_failure_message("smtp.gmail.com")
    assert "2-Step Verification" in message
    assert "https://myaccount.google.com/apppasswords" in message


def test_microsoft_failure_names_authenticated_smtp() -> None:
    """Tenants ship with SMTP AUTH off, which no amount of retyping fixes."""
    message = smtp.auth_failure_message("smtp.office365.com")
    assert "authenticated SMTP" in message
    assert "2-Step Verification" not in message


def test_unknown_host_still_gets_actionable_advice() -> None:
    message = smtp.auth_failure_message("mail.someisp.example")
    assert "app password" in message
