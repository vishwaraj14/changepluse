"""Windows: best effort only. NO private-storage guarantee is claimed on Windows.

This keeps ChangePlus usable on Windows without pretending to match Linux:

* links (symbolic links, junctions) and other reparse points are refused when seen by
  ``lstat`` before opening; the check is racy, because Windows has no O_NOFOLLOW;
* hard links and files that are not regular are refused;
* no access-control list is set or checked, so privacy depends on what the data
  folder inherits from the user profile;
* SQLite itself follows reparse points when it opens the database.

Neither this module nor its tests have been run on Windows, so no guarantee is claimed.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
from pathlib import Path

from changeplus.models import StorageError
from changeplus.storage.files._common import (
    MOVE_ASIDE_HINT,
    REPLACED_HINT,
    FileIdentity,
    check_regular_file,
    identity_of,
    side_files,
)

assert sys.platform == "win32"  # noqa: S101 - tells type checkers which platform this is for

_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT
_CREATE_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY | os.O_NOINHERIT


def _lstat(path: Path, what: str) -> os.stat_result | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError(f"cannot inspect the {what} {path}: {exc}") from exc
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise StorageError(f"the {what} {path} is a link (reparse point)", hint=MOVE_ASIDE_HINT)
    return info


def ensure_private_dir(path: Path, *, may_tighten: bool) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StorageError(f"cannot create the data folder {path}: {exc}") from exc
    if not path.is_dir():
        raise StorageError(f"the data folder {path} is not a folder")


def append_private(path: Path, data: bytes) -> None:
    info = _lstat(path, "audit log")
    if info is not None:
        check_regular_file(info, path, "audit log", owner_uid=None)
    try:
        fd = os.open(path, _APPEND, 0o600)
    except OSError as exc:
        raise StorageError(f"cannot open the audit log {path}: {exc}") from exc
    try:
        check_regular_file(os.fstat(fd), path, "audit log", owner_uid=None)
    except OSError as exc:
        os.close(fd)
        raise StorageError(f"cannot inspect the audit log {path}: {exc}") from exc
    except BaseException:
        os.close(fd)
        raise
    try:
        with os.fdopen(fd, "ab") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise StorageError(f"cannot write the audit log {path}: {exc}") from exc


def check_owned_file(path: Path) -> None:
    for file in (path, *side_files(path)):
        info = _lstat(file, "history database")
        if info is not None:
            check_regular_file(info, file, "history database", owner_uid=None)


def prepare_database_file(path: Path) -> FileIdentity:
    for side in side_files(path):
        info = _lstat(side, "history database side file")
        if info is not None:
            check_regular_file(info, side, "history database side file", owner_uid=None)
    try:
        fd = os.open(path, _CREATE_NEW, 0o600)
    except FileExistsError:
        info = _lstat(path, "history database")
        if info is None:
            raise StorageError(
                f"the history database {path} disappeared while it was being opened",
                hint=REPLACED_HINT,
            ) from None
        check_regular_file(info, path, "history database", owner_uid=None)
        return identity_of(info)
    except OSError as exc:
        raise StorageError(f"cannot create the history database {path}: {exc}") from exc
    try:
        return identity_of(os.fstat(fd))
    finally:
        os.close(fd)


def verify_opened_database(
    conn: sqlite3.Connection, path: Path, identity: FileIdentity
) -> None:
    info = _lstat(path, "history database")
    if info is None or identity_of(info) != identity:
        raise StorageError(
            f"the history database {path} was replaced while it was being opened",
            hint=REPLACED_HINT,
        )


def secure_database_files(path: Path, identity: FileIdentity) -> None:
    for file in [path, *side_files(path)]:
        info = _lstat(file, "history database file")
        if info is not None:
            check_regular_file(info, file, "history database file", owner_uid=None)
