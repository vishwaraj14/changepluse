"""Linux implementation (also loaded on macOS, where it is not yet verified).

See docs/architecture.md, "Storage: file safety", for the guarantees, the tests that
check them and the remaining limits.

Existing database files are inspected with ``lstat`` only and never opened here: on
POSIX systems, closing any descriptor for a file drops every lock this process holds
on it, including the locks of another SQLite connection in the same process.
"""

from __future__ import annotations

import os
import shlex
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

assert sys.platform != "win32"  # noqa: S101 - tells type checkers which platform this is for

# O_NOFOLLOW: a symbolic link makes the open fail instead of redirecting it.
# O_NONBLOCK: a FIFO cannot block the open (no effect on regular files).
_SAFE = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _SAFE
_CREATE_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _SAFE
_OPEN_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

_DATABASE = "history database"
_SIDE_FILE = "history database side file"
_AUDIT_LOG = "audit log"


def _lstat(path: Path, what: str) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError(f"cannot inspect the {what} {path}: {exc}") from exc


def _check(info: os.stat_result, path: Path, what: str) -> None:
    check_regular_file(info, path, what, owner_uid=os.geteuid())


# ---------------------------------------------------------------------------
# Data folder
# ---------------------------------------------------------------------------


def ensure_private_dir(path: Path, *, may_tighten: bool) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)  # the umask can only remove bits
    except OSError as exc:
        raise StorageError(f"cannot create the data folder {path}: {exc}") from exc
    try:
        info = path.stat()  # follows a data folder the user placed elsewhere with a link
    except OSError as exc:
        raise StorageError(f"cannot inspect the data folder {path}: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise StorageError(f"the data folder {path} is not a folder")
    if info.st_uid != os.geteuid():
        raise StorageError(
            f"the data folder {path} is owned by another user (uid {info.st_uid})",
            hint="ChangePlus keeps commit metadata only in a folder you own",
        )
    mode = stat.S_IMODE(info.st_mode)
    if not mode & 0o077:
        return
    if not may_tighten or path.is_symlink():
        raise StorageError(
            f"the data folder {path} is open to other users (mode {mode:04o})",
            hint=(
                "ChangePlus keeps commit metadata only in a private folder and does not "
                "change the permissions of a folder it did not choose. If it is safe, run: "
                f"chmod 700 {shlex.quote(str(path))}"
            ),
        )
    _tighten_folder(path, info)


def _tighten_folder(path: Path, checked: os.stat_result) -> None:
    """chmod 0700 through a descriptor of the very folder that was checked."""
    try:
        fd = os.open(path, _OPEN_FOLDER)
    except OSError as exc:
        raise StorageError(f"cannot secure the data folder {path}: {exc}") from exc
    try:
        now = os.fstat(fd)
        if identity_of(now) != identity_of(checked) or now.st_uid != os.geteuid():
            raise StorageError(
                f"the data folder {path} changed while it was being secured", hint=REPLACED_HINT
            )
        os.fchmod(fd, 0o700)
    except OSError as exc:
        raise StorageError(f"cannot secure the data folder {path}: {exc}") from exc
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


def append_private(path: Path, data: bytes) -> None:
    fd = _open_append(path)
    try:
        with os.fdopen(fd, "ab") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise StorageError(f"cannot write the {_AUDIT_LOG} {path}: {exc}") from exc


def _open_append(path: Path) -> int:
    """Open for appending, creating the file 0600. Only a private regular file is accepted.

    The checks and the chmod use the open descriptor, so they apply to the very file that
    is then written.
    """
    try:
        fd = os.open(path, _APPEND, 0o600)
    except OSError as exc:
        info = _lstat(path, _AUDIT_LOG)
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise StorageError(
                f"the {_AUDIT_LOG} {path} is a symbolic link", hint=MOVE_ASIDE_HINT
            ) from exc
        raise StorageError(f"cannot open the {_AUDIT_LOG} {path}: {exc}") from exc
    try:
        _check(os.fstat(fd), path, _AUDIT_LOG)
        os.fchmod(fd, 0o600)  # tighten a file created by an older version or by hand
    except OSError as exc:
        os.close(fd)
        raise StorageError(f"cannot secure the {_AUDIT_LOG} {path}: {exc}") from exc
    except BaseException:
        os.close(fd)
        raise
    return fd


# ---------------------------------------------------------------------------
# History database
# ---------------------------------------------------------------------------


def check_owned_file(path: Path) -> None:
    """Refuse a database of an earlier version that is a link or belongs to someone else."""
    for file in (path, *side_files(path)):
        info = _lstat(file, _DATABASE)
        if info is not None:
            _check(info, file, _DATABASE)


def prepare_database_file(path: Path) -> FileIdentity:
    for side in side_files(path):
        info = _lstat(side, _SIDE_FILE)
        if info is not None:
            _check(info, side, _SIDE_FILE)
    try:
        fd = os.open(path, _CREATE_NEW, 0o600)
    except FileExistsError:
        # Also taken for a dangling symbolic link: O_EXCL never follows one.
        info = _lstat(path, _DATABASE)
        if info is None:
            raise StorageError(
                f"the {_DATABASE} {path} disappeared while it was being opened",
                hint=REPLACED_HINT,
            ) from None
        _check(info, path, _DATABASE)
        return identity_of(info)
    except OSError as exc:
        raise StorageError(f"cannot create the {_DATABASE} {path}: {exc}") from exc
    try:  # a brand-new file: no other connection can hold a lock on it
        return identity_of(os.fstat(fd))
    except OSError as exc:
        raise StorageError(f"cannot inspect the {_DATABASE} {path}: {exc}") from exc
    finally:
        os.close(fd)


def verify_opened_database(
    conn: sqlite3.Connection, path: Path, identity: FileIdentity
) -> None:
    info = _lstat(path, _DATABASE)
    if info is None:
        raise StorageError(
            f"the {_DATABASE} {path} disappeared while it was being opened", hint=REPLACED_HINT
        )
    _check(info, path, _DATABASE)
    if identity_of(info) != identity:
        raise StorageError(
            f"the {_DATABASE} {path} was replaced while it was being opened", hint=REPLACED_HINT
        )
    # SQLite reports the file it opened with every symbolic link resolved.
    opened = [row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"]
    expected = str(Path(os.path.realpath(path.parent)) / path.name)
    if opened != [expected]:
        raise StorageError(
            f"SQLite opened {opened[0] if opened else 'nothing'} instead of the "
            f"{_DATABASE} {expected}",
            hint=REPLACED_HINT,
        )


def secure_database_files(path: Path, identity: FileIdentity) -> None:
    for file, what in [(path, _DATABASE), *((side, _SIDE_FILE) for side in side_files(path))]:
        info = _lstat(file, what)
        if info is None:
            if file == path:
                raise StorageError(
                    f"the {_DATABASE} {path} disappeared while it was being opened",
                    hint=REPLACED_HINT,
                )
            continue
        _check(info, file, what)
        if file == path and identity_of(info) != identity:
            raise StorageError(
                f"the {_DATABASE} {path} was replaced while it was being opened",
                hint=REPLACED_HINT,
            )
        if stat.S_IMODE(info.st_mode) & 0o077:
            _tighten_file(file, what, info)


def _tighten_file(path: Path, what: str, checked: os.stat_result) -> None:
    """chmod 0600 by path, right after ``lstat`` showed a private regular file there.

    Linux has no lchmod, and opening the file is not an option (see the module
    docstring). A process running as the same user could swap the path between the
    check and the chmod; the private data folder rules out everyone else.
    """
    try:
        path.chmod(0o600)  # follows a link: hence the lstat checks around it
        after = os.lstat(path)
    except OSError as exc:
        raise StorageError(f"cannot secure the {what} {path}: {exc}") from exc
    if stat.S_ISLNK(after.st_mode) or identity_of(after) != identity_of(checked):
        raise StorageError(
            f"the {what} {path} changed while it was being secured", hint=REPLACED_HINT
        )
