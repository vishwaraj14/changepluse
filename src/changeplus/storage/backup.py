"""Copies of the history database, made and put back with SQLite's own backup function.

Copying the file with ordinary tools can miss what is still in the ``-wal`` file, or join halves of
two versions. SQLite's function copies one moment in time, also while the database is in use.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from changeplus.models import StorageError
from changeplus.storage.files import check_owned_file, ensure_private_dir, prepare_database_file

FOLDER = "backups"
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL
_WAIT_SECONDS = 10.0
_NEEDED = {"repositories", "runs", "commits", "checkpoints"}


def _nothing(_: sqlite3.Connection) -> None:
    return None


def check_integrity(db: sqlite3.Connection) -> None:
    if [r[0] for r in db.execute("PRAGMA integrity_check")] != ["ok"]:
        raise StorageError("the history database is damaged")


def _within_time() -> Callable[[int, int, int], None]:
    """Python waits forever for a database that is in use. This makes it stop."""
    end = time.monotonic() + _WAIT_SECONDS
    last = -1

    def progress(_status: int, remaining: int, _total: int) -> None:
        nonlocal end, last
        if remaining != last:
            last, end = remaining, time.monotonic() + _WAIT_SECONDS
        elif time.monotonic() > end:
            raise sqlite3.OperationalError("the history database is in use by another program")

    return progress


def copy_database(
    source: sqlite3.Connection, target: Path,
    change: Callable[[sqlite3.Connection], None] = _nothing,
) -> None:  # fmt: skip
    """Copy ``source`` to the new, private file ``target``, and check the copy."""
    os.close(os.open(target, _NEW, 0o600))
    with closing(sqlite3.connect(target)) as writer:
        source.backup(writer, progress=_within_time(), sleep=0.05)
        change(writer)
        writer.commit()
        check_integrity(writer)
        # One plain file, without a -wal of its own. Opening it for use turns that on again.
        writer.execute("PRAGMA journal_mode = DELETE")


def back_up(source: sqlite3.Connection, database: Path, what: str = "") -> Path:
    """A checked copy in the ``backups`` folder next to ``database``. Complete, or not there."""
    try:
        ensure_private_dir(database.parent / FOLDER, may_tighten=False)
        stamp = f"{datetime.now(UTC):%Y%m%dT%H%M%S.%fZ}"
        target = database.parent / FOLDER / f"{database.stem}-{what}{stamp}.db"
        unfinished = target.with_suffix(".partial")
        try:
            copy_database(source, unfinished)
            unfinished.rename(target)
        finally:
            unfinished.unlink(missing_ok=True)
    except (OSError, sqlite3.Error, StorageError) as exc:
        why = exc.message if isinstance(exc, StorageError) else str(exc)
        raise StorageError(
            f"the history database could not be backed up: {why}",
            hint="nothing was changed; check that the disk has space for a second copy",
        ) from exc
    return target


def back_up_file(database: Path) -> Path:
    check_owned_file(database)
    with closing(sqlite3.connect(f"{database.absolute().as_uri()}?mode=ro", uri=True)) as source:
        return back_up(source, database)


def list_backups(database: Path) -> list[Path]:
    """Oldest first."""
    folder = database.parent / FOLDER
    found = [p for p in folder.glob("*.db") if p.is_file() and not p.is_symlink()]
    return sorted(found, key=lambda p: (p.stat().st_mtime_ns, p.name))


def backup_version(backup: Path, supported: int) -> int:
    """The schema version of a backup that can be put back. Anything else is refused."""
    check_owned_file(backup)
    try:
        with closing(sqlite3.connect(f"{backup.absolute().as_uri()}?mode=ro", uri=True)) as db:
            check_integrity(db)
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except (sqlite3.Error, StorageError) as exc:
        raise StorageError(f"{backup.name} is damaged or is not a database") from exc
    if _NEEDED - names or not 1 <= version <= supported:
        raise StorageError(f"{backup.name} is not a history database that this version can use")
    return version


def restore(backup: Path, database: Path, supported: int) -> Path | None:
    """Put ``backup`` in the place of ``database``. Returns a backup of what was there before.

    It is written through SQLite, in one transaction. An interruption leaves the old content, and an
    old ``-wal`` file can never be joined with the new content.
    """
    backup_version(backup, supported)
    before = back_up_file(database) if os.path.lexists(database) else None
    prepare_database_file(database)
    try:
        with (
            closing(sqlite3.connect(f"{backup.absolute().as_uri()}?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(database)) as target,
        ):
            source.backup(target, progress=_within_time(), sleep=0.05)
            check_integrity(target)
    except sqlite3.Error as exc:
        raise StorageError(
            f"the backup could not be put back: {exc}",
            hint="close other ChangePlus programs, such as an MCP server, and try again",
        ) from exc
    return before
