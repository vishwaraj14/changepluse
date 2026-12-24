"""File safety of the data folder and the history database (POSIX implementation).

These tests define the guarantees documented in docs/architecture.md, "Storage: file
safety". They have been run on Linux only; on macOS they run against the same code
but no result has been recorded there yet. Windows has no guarantee to test.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from changepulse.config.paths import Paths
from changepulse.config.settings import StorageMode
from changepulse.models import StorageError
from changepulse.storage import NullStore, SQLiteStore, open_store
from changepulse.storage.files._common import check_regular_file

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file-safety guarantees")

PRECIOUS = b"precious\n"


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def _umask() -> Iterator[None]:
    previous = os.umask(0o002)
    yield
    os.umask(previous)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture
def db(data: Path) -> Path:
    return data / "changepulse.db"


@pytest.fixture
def victim_db(tmp_path: Path) -> Path:
    """A SQLite database outside the data folder that ChangePulse must never touch."""
    folder = tmp_path / "elsewhere"
    folder.mkdir(mode=0o755)
    path = folder / "other.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE precious (x)")
    conn.execute("INSERT INTO precious VALUES (1)")
    conn.commit()
    conn.close()
    path.chmod(0o644)
    return path


@pytest.fixture
def victim_file(tmp_path: Path) -> Path:
    path = tmp_path / "notes.txt"
    path.write_bytes(PRECIOUS)
    path.chmod(0o644)
    return path


def snapshot(path: Path) -> tuple[bytes, int, list[str]]:
    """Content, mode and neighbouring files: everything a redirected write would change."""
    return path.read_bytes(), mode_of(path), sorted(p.name for p in path.parent.iterdir())


# ---------------------------------------------------------------------------
# The data folder
# ---------------------------------------------------------------------------

KINDS = ["sqlite", "audit"]


def use_folder(kind: str, folder: Path, *, may_tighten: bool, now: datetime) -> None:
    if kind == "sqlite":
        SQLiteStore.open(folder / "changepulse.db", may_tighten_dir=may_tighten).close()
    else:
        NullStore(folder / "audit.jsonl", may_tighten_dir=may_tighten).record_audit(
            now, "cli", "a", "t", {}
        )


@pytest.mark.parametrize("kind", KINDS)
class TestDataFolder:
    @pytest.mark.parametrize("umask", [0o000, 0o022])
    def test_new_folder_is_created_private(
        self, kind: str, tmp_path: Path, now: datetime, umask: int
    ) -> None:
        os.umask(umask)
        folder = tmp_path / "new" / "data"
        use_folder(kind, folder, may_tighten=False, now=now)
        assert mode_of(folder) == 0o700

    @pytest.mark.parametrize("loose", [0o755, 0o775, 0o777, 0o1777, 0o710])
    def test_default_folder_open_to_others_is_tightened(
        self, kind: str, tmp_path: Path, now: datetime, loose: int
    ) -> None:
        folder = tmp_path / "data"
        folder.mkdir()
        folder.chmod(loose)
        use_folder(kind, folder, may_tighten=True, now=now)
        assert mode_of(folder) == 0o700

    def test_custom_folder_open_to_others_is_refused_and_left_alone(
        self, kind: str, tmp_path: Path, now: datetime
    ) -> None:
        folder = tmp_path / "custom"
        folder.mkdir()
        folder.chmod(0o755)

        with pytest.raises(StorageError, match=r"open to other users \(mode 0755\)") as info:
            use_folder(kind, folder, may_tighten=False, now=now)

        assert info.value.hint is not None and "chmod 700" in info.value.hint
        assert mode_of(folder) == 0o755
        assert list(folder.iterdir()) == []  # nothing was written into it

    def test_private_custom_folder_is_used_unchanged(
        self, kind: str, data: Path, now: datetime
    ) -> None:
        use_folder(kind, data, may_tighten=False, now=now)
        assert mode_of(data) == 0o700

    def test_folder_owned_by_another_user_is_refused_even_at_the_default_location(
        self, kind: str, tmp_path: Path, now: datetime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = tmp_path / "data"
        folder.mkdir()
        folder.chmod(0o755)
        monkeypatch.setattr(os, "geteuid", lambda: folder.stat().st_uid + 1)

        with pytest.raises(StorageError, match="owned by another user"):
            use_folder(kind, folder, may_tighten=True, now=now)

        monkeypatch.undo()
        assert mode_of(folder) == 0o755
        assert list(folder.iterdir()) == []

    def test_default_folder_reached_through_a_link_is_not_changed(
        self, kind: str, tmp_path: Path, now: datetime
    ) -> None:
        """A data folder the user placed elsewhere is theirs: refused, not tightened."""
        real = tmp_path / "real"
        real.mkdir()
        real.chmod(0o755)
        link = tmp_path / "data"
        link.symlink_to(real, target_is_directory=True)

        with pytest.raises(StorageError, match="open to other users"):
            use_folder(kind, link, may_tighten=True, now=now)

        assert mode_of(real) == 0o755
        assert list(real.iterdir()) == []

    def test_file_in_place_of_the_folder_is_refused(
        self, kind: str, tmp_path: Path, now: datetime, victim_file: Path
    ) -> None:
        with pytest.raises(StorageError, match="cannot create the data folder"):
            use_folder(kind, victim_file, may_tighten=True, now=now)
        assert snapshot(victim_file)[:2] == (PRECIOUS, 0o644)


class TestOpenStoreFolderPolicy:
    @pytest.mark.parametrize("storage", [StorageMode.SQLITE, StorageMode.NONE])
    def test_only_the_default_location_is_tightened(
        self, tmp_path: Path, now: datetime, storage: StorageMode
    ) -> None:
        for default_location, expect in ((True, 0o700), (False, 0o755)):
            folder = tmp_path / f"data-{default_location}"
            folder.mkdir()
            folder.chmod(0o755)
            paths = Paths(tmp_path / "config", folder, default_location=default_location)
            try:
                store = open_store(storage, paths)
                store.record_audit(now, "cli", "a", "t", {})
                store.close()
            except StorageError as exc:
                assert not default_location and "open to other users" in str(exc)
            assert mode_of(folder) == expect

    def test_default_paths_are_marked_as_chosen_by_changepulse(self) -> None:
        assert Paths.default().default_location
        assert not Paths(Path("/c"), Path("/d")).default_location


# ---------------------------------------------------------------------------
# The history database is never redirected
# ---------------------------------------------------------------------------


class TestDatabaseIsNeverRedirected:
    """Before this change SQLite followed each of these links or names."""

    def test_symlink_to_another_database_is_refused(self, db: Path, victim_db: Path) -> None:
        before = snapshot(victim_db)
        db.symlink_to(victim_db)

        with pytest.raises(StorageError, match="is a symbolic link") as info:
            SQLiteStore.open(db)

        assert info.value.hint is not None and "move it aside" in info.value.hint
        assert snapshot(victim_db) == before  # content, mode, and no -wal or -shm created
        assert db.is_symlink() and db.readlink() == victim_db

    def test_symlink_to_another_file_is_refused(self, db: Path, victim_file: Path) -> None:
        before = snapshot(victim_file)
        db.symlink_to(victim_file)
        with pytest.raises(StorageError, match="is a symbolic link"):
            SQLiteStore.open(db)
        assert snapshot(victim_file) == before

    def test_dangling_symlink_creates_nothing(self, db: Path, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere.db"
        db.symlink_to(target)
        with pytest.raises(StorageError, match="is a symbolic link"):
            SQLiteStore.open(db)
        assert not target.exists()

    def test_hard_link_to_another_database_is_refused(self, db: Path, victim_db: Path) -> None:
        os.link(victim_db, db)
        before = victim_db.read_bytes(), mode_of(victim_db)
        with pytest.raises(StorageError, match="has 2 names"):
            SQLiteStore.open(db)
        assert (victim_db.read_bytes(), mode_of(victim_db)) == before

    def test_fifo_is_refused_without_blocking(self, db: Path) -> None:
        os.mkfifo(db, 0o600)

        def give_up(signum: int, frame: object) -> None:
            raise TimeoutError("opening the database blocked on a FIFO")

        previous = signal.signal(signal.SIGALRM, give_up)
        signal.alarm(5)
        try:
            with pytest.raises(StorageError, match="not a regular file"):
                SQLiteStore.open(db)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_folder_in_place_of_the_database_is_refused(self, db: Path) -> None:
        db.mkdir()
        with pytest.raises(StorageError, match="not a regular file"):
            SQLiteStore.open(db)

    @pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
    def test_symlinked_side_file_is_refused(
        self, db: Path, victim_file: Path, suffix: str
    ) -> None:
        before = snapshot(victim_file)
        db.with_name(db.name + suffix).symlink_to(victim_file)

        with pytest.raises(StorageError, match=r"side file .* is a symbolic link"):
            SQLiteStore.open(db)

        assert snapshot(victim_file) == before
        assert not db.exists()  # refused before the database was even created

    @pytest.mark.parametrize("suffix", ["-wal", "-shm"])
    def test_hard_linked_side_file_is_refused(
        self, db: Path, victim_file: Path, suffix: str
    ) -> None:
        os.link(victim_file, db.with_name(db.name + suffix))
        with pytest.raises(StorageError, match="has 2 names"):
            SQLiteStore.open(db)
        assert snapshot(victim_file)[:2] == (PRECIOUS, 0o644)


class SwappingConnection(sqlite3.Connection):
    """Runs ``swap`` after ChangePulse checked the path and before SQLite opens it."""

    swap: ClassVar[Callable[[], None]]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        type(self).swap()
        super().__init__(*args, **kwargs)


class TestDatabaseSwappedWhileOpening:
    """The same-user race: detected after the fact, before anything is written."""

    def test_swap_to_a_symlink_is_detected(self, db: Path, victim_db: Path) -> None:
        before = snapshot(victim_db)

        def swap() -> None:
            db.rename(db.with_name("checked.db"))
            db.symlink_to(victim_db)

        SwappingConnection.swap = staticmethod(swap)
        with pytest.raises(StorageError, match="is a symbolic link"):
            SQLiteStore.open(db, connection_factory=SwappingConnection)

        assert snapshot(victim_db) == before

    def test_swap_to_another_regular_file_is_detected(self, db: Path, data: Path) -> None:
        other = data / "other.db"
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE precious (x)")
        conn.commit()
        conn.close()
        before = other.read_bytes()

        def swap() -> None:
            db.rename(data / "checked.db")
            other.rename(db)

        SwappingConnection.swap = staticmethod(swap)
        with pytest.raises(StorageError, match="was replaced while it was being opened"):
            SQLiteStore.open(db, connection_factory=SwappingConnection)

        assert db.read_bytes() == before  # SQLite opened it, but nothing was written


# ---------------------------------------------------------------------------
# Regular database files
# ---------------------------------------------------------------------------


class TestRegularDatabaseFiles:
    @pytest.mark.parametrize("umask", [0o000, 0o022])
    def test_new_database_and_side_files_are_private(
        self, db: Path, now: datetime, umask: int
    ) -> None:
        os.umask(umask)
        store = SQLiteStore.open(db)
        try:
            store.ensure_repository("/work/a", "a", "sha1", now)
            assert mode_of(db) == 0o600
            for suffix in ("-wal", "-shm"):
                assert mode_of(db.with_name(db.name + suffix)) == 0o600
        finally:
            store.close()

    def test_existing_database_is_kept_and_tightened(self, db: Path, now: datetime) -> None:
        store = SQLiteStore.open(db)
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        store.close()
        db.chmod(0o644)

        store = SQLiteStore.open(db)
        try:
            assert store.ensure_repository("/work/a", "a", "sha1", now) == repo
            assert store.count_rows("repositories") == 1
        finally:
            store.close()
        assert mode_of(db) == 0o600

    def test_side_files_open_to_others_are_tightened(self, db: Path, now: datetime) -> None:
        SQLiteStore.open(db).close()
        db.chmod(0o644)
        other = sqlite3.connect(db, isolation_level=None)  # creates -wal and -shm at 0644
        other.execute("CREATE TABLE extra (x)")
        sides = [db.with_name(db.name + s) for s in ("-wal", "-shm")]
        assert [mode_of(p) for p in sides] == [0o644, 0o644]

        store = SQLiteStore.open(db)
        try:
            assert [mode_of(p) for p in (db, *sides)] == [0o600, 0o600, 0o600]
            other.execute("INSERT INTO extra VALUES (1)")  # the other connection still works
        finally:
            store.close()
            other.close()

    @pytest.mark.parametrize(
        ("holder_begins", "other_process_tries"),
        [
            # A write transaction holds the WAL write lock, in the -shm file.
            ("BEGIN IMMEDIATE", "BEGIN IMMEDIATE"),
            # Any open transaction holds a shared lock on the database file, which stops
            # another process from switching it out of WAL mode underneath it.
            ("BEGIN", "PRAGMA journal_mode = DELETE"),
        ],
    )
    def test_opening_never_drops_another_connections_lock(
        self, db: Path, holder_begins: str, other_process_tries: str
    ) -> None:
        """Closing a second descriptor of a file drops this process's POSIX locks on it.

        ChangePulse therefore never opens an existing database or side file itself.
        After a store is opened, a transaction of another connection in this process
        must still block another process.
        """
        SQLiteStore.open(db).close()
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("CREATE TABLE held (x)")
        holder.execute(holder_begins)
        holder.execute("SELECT count(*) FROM held").fetchone()
        if holder_begins == "BEGIN IMMEDIATE":
            holder.execute("INSERT INTO held VALUES (1)")
        probe = (
            "import sqlite3, sys\n"
            "conn = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=0)\n"
            "try:\n"
            "    row = conn.execute(sys.argv[2]).fetchone()\n"
            "    print('blocked: unchanged' if row == ('wal',) else 'acquired')\n"
            "except sqlite3.OperationalError as exc:\n"
            "    print('blocked:', exc)\n"
        )
        try:
            SQLiteStore.open(db).close()
            result = subprocess.run(
                [sys.executable, "-I", "-c", probe, str(db), other_process_tries],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        assert result.stdout.strip().startswith("blocked:"), result.stdout


# ---------------------------------------------------------------------------
# The shared check, for cases a test cannot create (another user's file)
# ---------------------------------------------------------------------------


def fake_stat(mode: int, *, nlink: int = 1, uid: int = 1000) -> os.stat_result:
    return os.stat_result((mode, 1, 1, nlink, uid, uid, 0, 0, 0, 0))


class TestCheckRegularFile:
    def test_accepts_a_private_regular_file_with_one_name(self) -> None:
        check_regular_file(fake_stat(stat.S_IFREG | 0o600), Path("f"), "file", owner_uid=1000)

    @pytest.mark.parametrize(
        ("info", "message"),
        [
            (fake_stat(stat.S_IFLNK | 0o777), "is a symbolic link"),
            (fake_stat(stat.S_IFIFO | 0o600), "is not a regular file"),
            (fake_stat(stat.S_IFDIR | 0o700), "is not a regular file"),
            (fake_stat(stat.S_IFCHR | 0o600), "is not a regular file"),
            (fake_stat(stat.S_IFREG | 0o600, nlink=2), "has 2 names"),
            (fake_stat(stat.S_IFREG | 0o600, uid=0), r"owned by another user \(uid 0\)"),
        ],
    )
    def test_refuses(self, info: os.stat_result, message: str) -> None:
        with pytest.raises(StorageError, match=message):
            check_regular_file(info, Path("f"), "file", owner_uid=1000)
