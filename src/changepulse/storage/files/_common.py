"""Checks shared by every platform implementation of :mod:`changepulse.storage.files`."""

from __future__ import annotations

import stat
from os import stat_result
from pathlib import Path

from changepulse.models import StorageError

FileIdentity = tuple[int, int]
"""``(st_dev, st_ino)``: which file a path named when it was checked."""

SIDE_FILE_SUFFIXES = ("-wal", "-shm", "-journal")
"""Files SQLite keeps next to a database, named after it."""

MOVE_ASIDE_HINT = (
    "ChangePulse never follows a link for its own files and never deletes or replaces "
    "them: move it aside, then run the command again"
)
REPLACED_HINT = (
    "another program running as you changed the data folder while ChangePulse was "
    "using it; check what else writes there, then run the command again"
)


def identity_of(info: stat_result) -> FileIdentity:
    return (info.st_dev, info.st_ino)


def side_files(database: Path) -> list[Path]:
    return [database.with_name(database.name + suffix) for suffix in SIDE_FILE_SUFFIXES]


def check_regular_file(
    info: stat_result, path: Path, what: str, *, owner_uid: int | None
) -> None:
    """Refuse anything but a regular file with one name, owned by ``owner_uid`` if given.

    ``info`` comes from ``lstat`` or ``fstat``, so a symbolic link is seen as a link.
    """
    if stat.S_ISLNK(info.st_mode):
        raise StorageError(f"the {what} {path} is a symbolic link", hint=MOVE_ASIDE_HINT)
    if not stat.S_ISREG(info.st_mode):
        raise StorageError(f"the {what} {path} is not a regular file", hint=MOVE_ASIDE_HINT)
    if info.st_nlink != 1:
        raise StorageError(
            f"the {what} {path} has {info.st_nlink} names (hard links)", hint=MOVE_ASIDE_HINT
        )
    if owner_uid is not None and info.st_uid != owner_uid:
        raise StorageError(
            f"the {what} {path} is owned by another user (uid {info.st_uid})",
            hint="ChangePulse only uses files you own; move it aside, then run the command again",
        )
