"""Secret redaction and safe diagnostics. All secrets here are made up."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from changepulse.security.redact import MAX_DIAGNOSTIC_CHARS, redact, safe_diagnostic

X = "Q7" * 40
SECRETS = {
    "aws": ("AKIA" + X[:16], ""),
    "github": ("ghp_" + X[:36], ""),
    "github fine-grained": ("github_pat_" + X[:60], ""),
    "gitlab": ("glpat-" + X[:20], ""),
    "slack": ("xoxb-" + X[:30], ""),
    "slack webhook": ("https://hooks.slack.com/services/" + X[:40], "https://"),
    "google": ("AIza" + X[:35], ""),
    "stripe": ("sk_live_" + X[:24], ""),
    "api key": ("sk-ant-" + X[:40], ""),
    "npm": ("npm_" + X[:36], ""),
    "pypi": ("pypi-" + X[:50], ""),
    "sendgrid": (f"SG.{X[:22]}.{X[:43]}", ""),
    "jwt": (f"eyJ{X[:20]}.eyJ{X[:30]}.{X[:30]}", ""),
}


@pytest.mark.parametrize("name", SECRETS)
def test_known_tokens_are_removed(name: str) -> None:
    secret, kept = SECRETS[name]
    result = redact(f"before {secret} after")
    assert X[:16] not in result.text
    assert result.text.startswith(f"before {kept}[REDACTED:")
    assert result.text.endswith("] after")
    assert result.count == 1


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("https://me:hunter2pass@example.invalid/x", "hunter2pass"),
        ("https://tokenvalue@example.invalid/x", "tokenvalue"),
        ("Authorization: Bearer abcdef0123456789abcdef", "abcdef0123456789"),
        ("password=correcthorse", "correcthorse"),
        ("DB_PASSWORD: 'correct horse'", "correct horse"),
        ('{"api_key": "abcdefgh"}', "abcdefgh"),
        ("secret: hunter2x", "hunter2x"),
        ("-----BEGIN RSA PRIV" "ATE KEY-----\nMIIabc\n-----END RSA PRIV" "ATE KEY-----", "MIIabc"),
        ("-----BEGIN OPENSSH PRIV" "ATE KEY-----\nMIIabc cut off", "MIIabc"),
    ],
)
def test_credentials_in_context_are_removed(text: str, secret: str) -> None:
    result = redact(text)
    assert secret not in result.text
    assert result.count >= 1
    assert redact(result.text) == type(result)(result.text, 0)  # stable when repeated


@pytest.mark.parametrize(
    "text",
    [
        "Fix token: expired sessions are renewed",
        "Rename password field to passphrase",
        "Merge branch 'feature/secret-santa'",
        "see https://example.invalid/a/b and ada@example.invalid",
        "a" * 40,
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert redact(text).text == text


def test_hostile_text_is_fast() -> None:
    size = 200_000
    started = time.monotonic()
    key = "-----BEGIN PRIVATE KEY-----"
    for piece in ("eyJ", "password", "://a", key, "sk-", "bearer ", "a=", " "):
        redact(piece * (size // len(piece)))
    assert time.monotonic() - started < 10


def test_safe_diagnostic() -> None:
    home = Path("/home/someone")
    assert safe_diagnostic("/home/someone/repo", home=home) == "~/repo"
    assert safe_diagnostic("/home/someone-else/repo", home=home) == "/home/someone-else/repo"
    shown = safe_diagnostic("a\nb\x1b[31m\u202e\udcff", home=home)
    assert shown == "a\\x0ab\\x1b[31m\\u202e\\xff"
    assert "hunter2pass" not in safe_diagnostic("x://me:hunter2pass@h", home=home)
    assert len(safe_diagnostic("y" * 5000, home=home)) == MAX_DIAGNOSTIC_CHARS + 3
