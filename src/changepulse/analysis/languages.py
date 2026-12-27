"""Which source files ChangePulse may read, by name alone.

The Git runner builds its fixed list of paths from this file, so the content of any other file,
such as ``.env`` or a key, is never requested from git.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

SUFFIXES = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
}  # fmt: skip

LABELS = {"python": "Python", "javascript": "JavaScript", "typescript": "TypeScript",
          "tsx": "TypeScript"}  # fmt: skip

_PRIVATE = (".env*", "secret.*", "secrets.*", "credential.*", "credentials.*", "id_rsa*",
            "id_ed25519*")  # fmt: skip
"""Never read, even with a supported ending. ``*`` is the only wildcard."""

CODE_PATHS = (
    *(f":(glob,icase)**/*{suffix}" for suffix in SUFFIXES),
    *(f":(exclude,glob,icase)**/{name}" for name in _PRIVATE),
)

_PRIVATE_NAME = re.compile("|".join(re.escape(n).replace(r"\*", ".*") for n in _PRIVATE), re.I)


def language_of(path: str) -> str | None:
    return SUFFIXES.get(PurePosixPath(path).suffix.lower())


def is_private(path: str) -> bool:
    return _PRIVATE_NAME.fullmatch(PurePosixPath(path).name) is not None
