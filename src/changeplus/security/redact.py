"""Removing recognizable secrets from text.

Patterns catch secrets with a known shape. They cannot recognize an arbitrary password in
free text, so redaction is a second line of defence, never the only one.

Every pattern uses bounded repetition, so hostile text cannot make matching slow.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

MAX_DIAGNOSTIC_CHARS = 300

_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private-key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
            r"(?:(?!-----END )[\s\S])*(?:-----END [A-Z0-9 ]{0,40}-----)?"
        ),
    ),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_\w{20,255})")),
    ("gitlab-token", re.compile(r"\bglpat-[\w-]{20,255}")),
    ("slack-token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,255}")),
    ("slack-webhook", re.compile(r"hooks\.slack\.com/services/[\w/]{20,255}")),
    ("google-key", re.compile(r"\bAIza[\w-]{35}")),
    ("stripe-key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,255}")),
    ("api-key", re.compile(r"\bsk-[\w-]{20,255}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}")),
    ("pypi-token", re.compile(r"\bpypi-[\w-]{32,1000}")),
    ("sendgrid-key", re.compile(r"\bSG\.[\w-]{16,64}\.[\w-]{16,64}")),
    ("jwt", re.compile(r"\beyJ[\w-]{10,2000}\.eyJ[\w-]{10,4000}\.[\w-]{10,2000}")),
)

_URL_CREDENTIALS = re.compile(r"(?<=://)(?!\[REDACTED)[^\s/@]{1,500}@")
_AUTH_HEADER = re.compile(r"(?i)\b((?:bearer|basic)\s{1,5})(?=\S{0,500}\d)[\w.~+/=-]{16,2000}")

_NAME_PATTERN = r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
# name="value", name='value'; name=value; and name: value, where a bare value after a
# colon must contain a digit so that prose such as "token: expired" is left alone.
_ASSIGNMENT = re.compile(
    rf"(?i)({_NAME_PATTERN}[\w.-]{{0,20}}[\"']?\s{{0,5}}[:=]\s{{0,5}})(?!\[REDACTED)"
    r"(?:\"[^\"\n]{4,500}\"|'[^'\n]{4,500}'"
    r"|(?<==)[^\s\"',;&]{6,500}"
    r"|(?=[^\s\"',;&]{0,500}\d)[^\s\"',;&]{6,500})"
)


@dataclass(frozen=True, slots=True)
class Redacted:
    text: str
    count: int


def redact(text: str) -> Redacted:
    """Replace recognizable secrets with ``[REDACTED:<kind>]``."""
    total = 0
    for kind, pattern in _TOKEN_PATTERNS:
        text, n = pattern.subn(f"[REDACTED:{kind}]", text)
        total += n
    for replacement, pattern in (
        ("[REDACTED:url-credentials]@", _URL_CREDENTIALS),
        (r"\1[REDACTED:credentials]", _AUTH_HEADER),
        (r"\1[REDACTED:secret]", _ASSIGNMENT),
    ):
        text, n = pattern.subn(replacement, text)
        total += n
    return Redacted(text, total)


def visible(text: str) -> str:
    """Make control, bidi and invalid characters visible, on one line."""
    return "".join(_escape(c) for c in text)


def _escape(char: str) -> str:
    code = ord(char)
    if 0xDC80 <= code <= 0xDCFF:  # a byte that was not valid UTF-8 (surrogateescape)
        return f"\\x{code - 0xDC00:02x}"
    # Cc control, Cf format (includes bidi overrides), Cs surrogate, Zl/Zp line breaks
    if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}:
        return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"
    return char


def safe_diagnostic(value: str | Path, *, home: Path | None = None) -> str:
    """Prepare a path or ref for an error message or a log line.

    Removes secrets, shortens the home folder to ``~``, makes control characters visible
    and limits the length. The result is always one line of printable text.
    """
    text = str(value)
    home_text = str(home if home is not None else Path.home())
    if len(home_text) > 1:
        text = re.sub(rf"{re.escape(home_text)}(?=/|\\|$)", "~", text)
    text = visible(redact(text).text)
    if len(text) > MAX_DIAGNOSTIC_CHARS:
        text = text[:MAX_DIAGNOSTIC_CHARS] + "..."
    return text
