"""Copies of the database: before an upgrade, on request, and put back again."""

from __future__ import annotations

import json
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from changeplus.models import StorageError
from changeplus.storage import backup as module
from changeplus.storage import db as storage
from changeplus.storage.backup import (
    back_up_file,
    backup_version,
    list_backups,
    restore,
)
from changeplus.storage.db import SQLiteStore, load_migrations, migrate

LATEST = len(load_migrations())


def make(folder: Path, version: int = 2) -> Path:
    """A database as an earlier version left it, with one repository in the -wal file."""
    folder.mkdir(mode=0o700)
    path = folder / "changeplus.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        migrate(db, load_migrations()[:version])
        db.execute("INSERT INTO repositories VALUES (1, '/work/a', 'a', 'sha1', 'x')")
        db.execute("INSERT INTO runs (id, repo_id, kind, status, schema_version, evidence_level,"
                   " started_at) VALUES ('r1', 1, 'daily', 'complete', '1.0', 'metadata', 'x')")  # fmt: skip
    path.chmod(0o600)
    return path


def ask(path: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def version(path: Path) -> object:
    return ask(path, "PRAGMA user_version")[0][0]


def dump(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


def test_an_upgrade_makes_a_backup_first(tmp_path: Path) -> None:
    path = make(tmp_path / "data")
    before = dump(path)
    SQLiteStore.open(path).close()
    (copy,) = list_backups(path)
    assert copy.name.startswith("changeplus-schema2-")
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert stat.S_IMODE(copy.parent.stat().st_mode) == 0o700
    assert (version(copy), version(path)) == (2, LATEST)
    assert dump(copy) == before
    assert ask(path, "SELECT root_path FROM repositories") == [("/work/a",)]
    assert ask(path, "SELECT id, status FROM runs") == [("r1", "complete")]
    ((action, details),) = ask(path, "SELECT action, details FROM audit")
    assert action == "upgrade_database"
    assert json.loads(str(details)) == {"backup": copy.name, "from": 2, "to": LATEST}

    SQLiteStore.open(path).close()
    assert list_backups(path) == [copy], "only an upgrade makes one"


def test_what_another_program_has_not_written_back_is_in_the_backup(tmp_path: Path) -> None:
    path = make(tmp_path / "data")
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("PRAGMA wal_autocheckpoint = 0")
        other.execute("INSERT INTO repositories VALUES (2, '/work/b', 'b', 'sha1', 'x')")
        assert path.with_name("changeplus.db-wal").stat().st_size > 0
        copy = back_up_file(path)
        assert len(ask(copy, "SELECT * FROM repositories")) == 2


def test_a_new_database_needs_no_backup(tmp_path: Path) -> None:
    path = tmp_path / "data/changeplus.db"
    SQLiteStore.open(path).close()
    assert list_backups(path) == []


def test_without_a_backup_there_is_no_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make(tmp_path / "data")

    def full(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(module, "copy_database", full)
    with pytest.raises(StorageError, match=r"could not be backed up.*full") as caught:
        SQLiteStore.open(path)
    assert "nothing was changed" in str(caught.value.hint)
    assert version(path) == 2
    assert list((path.parent / "backups").iterdir()) == []


def test_a_failed_upgrade_changes_nothing_and_can_be_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make(tmp_path / "data")
    before = dump(path)
    good = load_migrations()
    bad = [*good[:2], (3, good[2][1] + "\nINSERT INTO missing VALUES (1);")]
    monkeypatch.setattr(storage, "load_migrations", lambda: bad)
    for _ in range(3):
        with pytest.raises(StorageError, match="migration 003 failed"):
            SQLiteStore.open(path)
    assert (version(path), dump(path)) == (2, before)
    assert list_backups(path) == [], "attempts that changed nothing leave no copies"
    monkeypatch.setattr(storage, "load_migrations", lambda: good)
    SQLiteStore.open(path).close()
    assert version(path) == LATEST


_KILLED = """
import sys
from pathlib import Path
from changeplus.storage import db
good = db.load_migrations()
slow = ("CREATE TABLE slow (n); INSERT INTO slow WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL"
        " SELECT n + 1 FROM c LIMIT 1000000000) SELECT n FROM c;")
db.load_migrations = lambda: [*good[:2], (3, good[2][1] + slow)]
db.SQLiteStore.open(Path(sys.argv[1]))
"""


def test_an_upgrade_that_is_killed_is_repeated(tmp_path: Path) -> None:
    path = make(tmp_path / "data")
    before = dump(path)
    process = subprocess.Popen([sys.executable, "-c", _KILLED, str(path)])
    try:
        side = path.with_name("changeplus.db-wal")
        end = time.monotonic() + 30
        while not (list_backups(path) and side.exists() and side.stat().st_size > 5_000_000):
            assert process.poll() is None
            assert time.monotonic() < end
            time.sleep(0.02)
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait()
    assert (version(path), dump(path)) == (2, before), "the half-done upgrade does not count"
    SQLiteStore.open(path).close()
    assert version(path) == LATEST
    assert ask(path, "SELECT id FROM runs") == [("r1",)]
    assert ask(path, "SELECT 1 FROM sqlite_master WHERE name = 'slow'") == []
    assert all(dump(copy) == before for copy in list_backups(path))


def test_two_programs_upgrade_at_the_same_time(tmp_path: Path) -> None:
    path = make(tmp_path / "data")
    problems: list[Exception] = []

    def work() -> None:
        try:
            SQLiteStore.open(path).close()
        except Exception as exc:  # noqa: BLE001 - shown by the assertion
            problems.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []
    assert version(path) == LATEST
    assert len(ask(path, "SELECT * FROM runs")) == 1


def test_restoring(tmp_path: Path) -> None:
    path = make(tmp_path / "data")
    SQLiteStore.open(path).close()
    (old,) = list_backups(path)
    kept = old.read_bytes()
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("DELETE FROM runs")
        db.execute("PRAGMA wal_autocheckpoint = 0")
        # A second connection, so that the -wal file stays there while the backup is put back.
        with closing(sqlite3.connect(path)) as other:
            assert other.execute("SELECT count(*) FROM runs").fetchone() == (0,)
            before = restore(old, path, LATEST)
            assert other.execute("SELECT id FROM runs").fetchall() == [("r1",)]
    assert version(path) == 2
    assert dump(path) == dump(old)
    assert old.read_bytes() == kept
    assert before is not None
    assert (version(before), ask(before, "SELECT * FROM runs")) == (LATEST, [])
    restore(before, path, LATEST)  # and back again
    assert (version(path), ask(path, "SELECT * FROM runs")) == (LATEST, [])
    assert restore(old, tmp_path / "data/other.db", LATEST) is None


def test_what_cannot_be_restored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make(tmp_path / "data")
    good = back_up_file(path)
    before = dump(path)
    folder = good.parent
    (folder / "text.db").write_text("not a database, but long enough to look at" * 30)
    damaged = folder / "damaged.db"
    damaged.write_bytes(good.read_bytes()[:-5000])
    with closing(sqlite3.connect(folder / "foreign.db")) as db:
        db.execute("CREATE TABLE a (x)")
    newer = folder / "newer.db"
    shutil.copy(good, newer)
    with closing(sqlite3.connect(newer)) as db:
        db.execute("PRAGMA user_version = 99")
    for name in ("text", "damaged", "foreign", "newer"):
        (folder / f"{name}.db").chmod(0o600)
        with pytest.raises(StorageError):
            restore(folder / f"{name}.db", path, LATEST)
    assert dump(path) == before
    assert backup_version(good, LATEST) == 2

    monkeypatch.setattr(module, "_WAIT_SECONDS", 0.2)
    with closing(sqlite3.connect(path, isolation_level=None)) as busy:
        busy.execute("BEGIN IMMEDIATE")
        with pytest.raises(StorageError, match="in use"):
            restore(good, path, LATEST)
        busy.execute("ROLLBACK")
    assert dump(path) == before
