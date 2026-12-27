"""Bringing over what version 0.1.0 kept in its own folders.

The old folders are only read. Everything is built in a temporary folder next to the new one, which
then gets its final name in one step. An interrupted copy therefore leaves nothing that is used, and
the next run starts again. If two programs copy at the same time, the first one to finish wins.
"""

from __future__ import annotations

import errno
import json
import os
import secrets
import shutil
import sqlite3
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import platformdirs

from changeplus.config.paths import Paths
from changeplus.config.permissions import granted_repositories
from changeplus.core.dates import format_utc
from changeplus.models import ChangePlusError, StorageError
from changeplus.storage.backup import copy_database
from changeplus.storage.files import check_owned_file

OLD_NAME = "changepulse"
OLD_DATABASE = f"{OLD_NAME}.db"
RECORD = f"migrated-from-{OLD_NAME}.json"
_READ = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL


@dataclass(frozen=True, slots=True)
class Migration:
    """``not_copied`` are links and other special files, by their path in the old folder."""

    settings_from: Path | None = None
    data_from: Path | None = None
    backup: Path | None = None
    rows: Mapping[str, int] | None = None
    not_copied: tuple[str, ...] = ()

    @property
    def happened(self) -> bool:
        return self.settings_from is not None or self.data_from is not None


def old_paths() -> Paths:
    return Paths(
        Path(platformdirs.user_config_dir(OLD_NAME, appauthor=False)),
        Path(platformdirs.user_data_dir(OLD_NAME, appauthor=False)),
    )


def has_settings(paths: Paths) -> bool:
    return any(os.path.lexists(p) for p in (paths.config_file, paths.permissions_file))


def has_data(paths: Paths) -> bool:
    """An empty folder does not count: 0.1.0 made one even if it was never set up."""
    kept = (paths.data_dir / OLD_DATABASE, paths.reports_dir, paths.releases_dir, paths.audit_log)
    return any(os.path.lexists(p) for p in kept)


def read_record(new: Paths) -> dict[str, Any] | None:
    """What an earlier migration wrote down."""
    try:
        found = json.loads((new.data_dir / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def migrate(old: Paths, new: Paths, *, now: datetime) -> Migration:
    """Copy each old folder that has no new one yet. Safe to call every time."""
    settings = data = False
    result = Migration()
    try:
        # Settings go first: a finished data folder means that everything is done.
        # Without this order, permissions that the user removed later could come back.
        if os.path.lexists(new.data_dir):
            pass
        elif new.config_dir == new.data_dir:  # macOS has one folder for both: one step, or nothing
            if has_settings(old) or has_data(old):
                copied, result = _copy_data(old, new, now, with_settings=True)
                settings, data = copied and has_settings(old), copied and has_data(old)
        else:
            if has_settings(old) and not os.path.lexists(new.config_dir):
                settings = _copy_settings(old, new)
            if has_data(old):
                data, result = _copy_data(old, new, now)
    except (OSError, sqlite3.Error, ChangePlusError) as exc:
        why = exc.message if isinstance(exc, ChangePlusError) else str(exc)
        raise StorageError(
            f"what version 0.1.0 kept could not be copied: {why}",
            hint=f"nothing in {old.data_dir} was changed. Fix the problem and run the command "
            "again, or move that folder aside to start with an empty history",
        ) from exc
    return Migration(
        old.config_dir if settings else None, old.data_dir if data else None,
        result.backup, result.rows, result.not_copied,
    )  # fmt: skip


@contextmanager
def _staging(final: Path) -> Iterator[Path]:
    final.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = final.with_name(f"{final.name}.{secrets.token_hex(4)}.copying")
    folder.mkdir(mode=0o700)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)  # already renamed if all went well


def _publish(folder: Path, final: Path) -> bool:
    """Give the finished copy its name. False if another program was faster."""
    try:
        folder.rename(final)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
            return False
        raise
    return True


# -- settings -------------------------------------------------------------------------


def _copy_settings(old: Paths, new: Paths) -> bool:
    with _staging(new.config_dir) as folder:
        _copy_settings_into(folder, old)
        return _publish(folder, new.config_dir)


def _copy_settings_into(folder: Path, old: Paths) -> None:
    # Refuses a file that others could have written, so that a copy cannot make it look trusted.
    granted_repositories(old.permissions_file)
    for source in (old.config_file, old.permissions_file):
        if source.exists():
            follow = source == old.config_file  # may be a link into a dotfiles folder
            _copy_file(source.resolve() if follow else source, folder / source.name)


# -- data -----------------------------------------------------------------------------


def _copy_data(
    old: Paths, new: Paths, now: datetime, *, with_settings: bool = False
) -> tuple[bool, Migration]:
    with _staging(new.data_dir) as folder:
        if with_settings:
            _copy_settings_into(folder, old)
        backup, rows = None, None
        # The database first: a report's files exist before the database mentions them, so
        # everything it mentions is there when the files are copied.
        source = old.data_dir / OLD_DATABASE
        if os.path.lexists(source):
            stamp = now.strftime("%Y%m%dT%H%M%SZ")
            (folder / "backups").mkdir(mode=0o700)
            backup = Path("backups") / f"{OLD_NAME}-{stamp}.db"
            rows = _copy_database(source, folder / backup, folder / new.database_file.name,
                                  (str(old.data_dir), str(new.data_dir)))  # fmt: skip
        skipped = [
            str(path.relative_to(old.data_dir))
            for name in (old.reports_dir, old.releases_dir, old.audit_log)
            for path in _copy_tree(name, folder / name.name)
        ]
        record = {
            "from": str(old.data_dir), "settings_from": str(old.config_dir),
            "at": format_utc(now), "backup": str(backup) if backup else None,
            "rows": rows, "not_copied": skipped,
        }  # fmt: skip
        with os.fdopen(os.open(folder / RECORD, _NEW, 0o600), "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record, indent=2) + "\n")
        if not _publish(folder, new.data_dir):
            return False, Migration()
    return True, Migration(
        backup=new.data_dir / backup if backup else None, rows=rows, not_copied=tuple(skipped)
    )


def _copy_file(source: Path, target: Path) -> None:
    """Copy a regular file, private, with its time. Links are not followed."""
    fd = os.open(source, _READ)
    with os.fdopen(fd, "rb") as reader:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise StorageError(f"{source} is not a regular file")
        with os.fdopen(os.open(target, _NEW, 0o600), "wb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))


def _copy_tree(source: Path, target: Path) -> Iterator[Path]:
    """Copy a file or folder. Yields what was left out."""
    try:
        mode = os.lstat(source).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISREG(mode):
        _copy_file(source, target)
    elif stat.S_ISDIR(mode):
        target.mkdir(mode=0o700)
        for entry in sorted(source.iterdir()):
            yield from _copy_tree(entry, target / entry.name)
    else:
        yield source


# -- database ---------------------------------------------------------------------------


def _tables(db: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        " ORDER BY name"
    )]  # fmt: skip
    return {n: int(db.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0]) for n in names}  # noqa: S608


def _snapshot(source: Path, target: Path, change: Callable[[sqlite3.Connection], None]) -> None:
    uri = f"{source.absolute().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as reader:
        copy_database(reader, target, change)


def _copy_database(
    source: Path, backup: Path, target: Path, moved: tuple[str, str]
) -> dict[str, int]:
    """An unchanged copy to keep, and one to use, in which reports have their new place."""
    check_owned_file(source)

    def move_reports(db: sqlite3.Connection) -> None:
        before, after = (path.rstrip("/") + "/" for path in moved)
        if "runs" in _tables(db):
            db.execute(
                "UPDATE runs SET output_dir = ? || substr(output_dir, ?)"
                " WHERE substr(output_dir, 1, ?) = ?",
                (after, len(before) + 1, len(before), before),
            )

    _snapshot(source, backup, lambda _: None)
    _snapshot(backup, target, move_reports)
    with closing(sqlite3.connect(backup)) as one, closing(sqlite3.connect(target)) as two:
        rows, copied = _tables(one), _tables(two)
    if rows != copied:
        raise StorageError("the copy of the history database is not complete")
    return rows
