"""Configuration parsing tests."""

import os
import subprocess
import sys
from pathlib import Path

from core.config import Settings


def test_empty_optional_numeric_environment_allows_settings_to_start(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K", "")
    monkeypatch.setenv("OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K", "   ")

    settings = Settings(_env_file=None)

    assert settings.openai_compatible_input_credits_per_1k is None
    assert settings.openai_compatible_output_credits_per_1k is None


def test_optional_numeric_environment_parses_configured_rates(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K", "1.25")
    monkeypatch.setenv("OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K", "2.5")

    settings = Settings(_env_file=None)

    assert settings.openai_compatible_input_credits_per_1k == 1.25
    assert settings.openai_compatible_output_credits_per_1k == 2.5


def test_app_starts_with_empty_optional_numeric_environment(tmp_path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    environment = {
        "PATH": os.environ.get("PATH", ""),
        # Windows sockets refuse to initialise in a process without it (WinError 10106).
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "PYTHONPATH": str(repo_root),
        "OPENAI_COMPATIBLE_INPUT_CREDITS_PER_1K": "",
        "OPENAI_COMPATIBLE_OUTPUT_CREDITS_PER_1K": "",
    }

    result = subprocess.run(
        [sys.executable, "-c", "from api.main import app; assert app.title == 'Okom by Koso API'"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_admin_emails_parses_a_comma_separated_list(monkeypatch) -> None:
    """The operator bootstrap. Typing it into a compose file should not need care."""
    monkeypatch.setenv("ADMIN_EMAILS", " Founder@Okom.ai , ops@koso.ai,, ")

    settings = Settings(_env_file=None)

    assert settings.admin_email_list == ["founder@okom.ai", "ops@koso.ai"]


def test_admin_emails_is_empty_by_default(monkeypatch) -> None:
    """Nobody is an operator on a bare checkout, including the first user."""
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)

    assert Settings(_env_file=None).admin_email_list == []
