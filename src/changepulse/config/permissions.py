"""The repository access permission.

Stored in ``permissions.toml`` in the user's config folder, keyed by the repository's
canonical path::

    version = 1

    [repositories."/home/me/project"]
    history = true
    code = true

``history`` allows commits, messages, names and counts. ``code`` also allows reading source files,
is never implied by ``history``, and means nothing without it.

Only ``changepulse init`` writes this file. Anything missing means "not granted";
anything malformed is an error, never a grant.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any

from changepulse.config.settings import _read_toml
from changepulse.models import ConfigError

_VERSION = 1


def _check_file(path: Path) -> None:
    """Only the user may be able to grant access: refuse a file others can write."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ConfigError(f"cannot inspect {path}: {exc.strerror}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"{path} is not a regular file")
    if sys.platform != "win32" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ConfigError(
            f"{path} can be changed by another user, so it is not trusted",
            hint="make sure you own it, then run chmod 600 on it",
        )


def _read_repositories(permissions_file: Path) -> dict[str, Any]:
    _check_file(permissions_file)
    raw = _read_toml(permissions_file, follow_symlinks=False)
    if raw is None:
        return {}
    if raw.get("version") != _VERSION or set(raw) - {"version", "repositories"}:
        raise ConfigError(f"{permissions_file} has an unknown version or unknown keys")
    repositories = raw.get("repositories", {})
    if not isinstance(repositories, dict):
        raise ConfigError(f"{permissions_file}: repositories must be a table")
    return repositories


def _granted(permissions_file: Path, entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("history"), bool):
        raise ConfigError(f"{permissions_file}: each repository needs history = true or false")
    if not isinstance(entry.get("code", False), bool):
        raise ConfigError(f"{permissions_file}: code must be true or false")
    return bool(entry["history"])


def history_access_granted(permissions_file: Path, canonical_root: Path) -> bool:
    """Whether the user has allowed ChangePulse to read this repository's history."""
    entry = _read_repositories(permissions_file).get(str(canonical_root))
    return entry is not None and _granted(permissions_file, entry)


def code_access_granted(permissions_file: Path, canonical_root: Path) -> bool:
    """Whether the user has also allowed ChangePulse to read this repository's source code."""
    entry = _read_repositories(permissions_file).get(str(canonical_root))
    return entry is not None and _granted(permissions_file, entry) and entry.get("code") is True


def granted_repositories(permissions_file: Path) -> list[Path]:
    """Every repository whose history ChangePulse may read, in alphabetical order."""
    entries = _read_repositories(permissions_file)
    return [Path(root) for root in sorted(entries) if _granted(permissions_file, entries[root])]


def set_history_access(permissions_file: Path, canonical_root: Path, *, allowed: bool) -> bool:
    """Record the user's decision. Returns whether anything changed.

    Withdrawing history access withdraws source code access too. The caller holds the
    permissions lock and has made the config folder private.
    """
    return _change(permissions_file, canonical_root, history=allowed, code=None)


def set_code_access(permissions_file: Path, canonical_root: Path, *, allowed: bool) -> bool:
    """The same for source code. It can only be given where history access is."""
    return _change(permissions_file, canonical_root, history=None, code=allowed)


def _change(
    permissions_file: Path, canonical_root: Path, *, history: bool | None, code: bool | None
) -> bool:
    """``None`` leaves a permission as it is."""
    root = str(canonical_root)
    if not root.isprintable():
        raise ConfigError("access cannot be recorded for a path with unprintable characters")
    entries = _read_repositories(permissions_file)
    access = {
        name: (granted := _granted(permissions_file, entry), granted and entry.get("code", False))
        for name, entry in entries.items()
    }
    if any(set(entry) - {"history", "code"} for entry in entries.values()):
        raise ConfigError(
            f"{permissions_file} holds settings this version does not know, so it was not changed"
        )
    before = access.get(root, (False, False))
    may_read = before[0] if history is None else history
    if code and not may_read:
        raise ConfigError("source code access needs history access first")
    after = (may_read, may_read and (before[1] if code is None else code))
    if after == before:
        return False
    access[root] = after
    text = f"version = {_VERSION}\n" + "".join(
        # A JSON string without control characters is also a TOML basic string.
        f"\n[repositories.{json.dumps(name, ensure_ascii=False)}]\nhistory = true\n"
        + ("code = true\n" if source else "")
        for name, (on, source) in sorted(access.items())
        if on
    )
    write_private(permissions_file, text)
    return True


def write_private(path: Path, text: str) -> None:
    """Replace a config file in one step, readable by the user only."""
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ConfigError(f"cannot write {path}: {exc.strerror}") from exc
