"""Failure handling of the SQLite history (SQLite review findings 1-4 and 6).

Real SQLite failures are used wherever SQLite produces them on demand:

* a COMMIT that fails: with ``PRAGMA defer_foreign_keys`` a foreign-key violation is
  only detected by COMMIT;
* disk full: ``PRAGMA max_page_count`` makes SQLite return SQLITE_FULL, after which
  SQLite rolls the whole transaction back by itself;
* a file that is not a database, and databases with a damaged page.

Failures SQLite cannot be made to produce on demand (an I/O error, a ROLLBACK that
fails) are injected by :class:`FaultyConnection`, a real connection that raises a
chosen error instead of running a chosen statement.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar

import pytest

from changepulse.models import (
    InvalidModelError,
    NewRun,
    ReportMode,
    RunKind,
    RunStatus,
    StorageError,
)
from changepulse.storage import NullStore, RunResult, SQLiteStore
from tests.conftest import CommitFactory, sha_for

REF = "refs/heads/main"


class FaultyConnection(sqlite3.Connection):
    """A real SQLite connection with failures injected by statement prefix.

    Each test gets its own subclass (see the ``faulty`` fixture), so the settings
    below never leak between tests.
    """

    failures: ClassVar[dict[str, sqlite3.Error]]
    after_begin: ClassVar[tuple[str, ...]]
    roll_back_first: ClassVar[bool]  # imitate SQLite rolling back by itself, then failing
    opened: ClassVar[list[FaultyConnection]]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        type(self).opened.append(self)

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        for prefix, error in self.failures.items():
            if sql.startswith(prefix):
                if self.roll_back_first and self.in_transaction:
                    super().execute("ROLLBACK")
                raise error
        cursor = super().execute(sql, parameters)
        if sql == "BEGIN IMMEDIATE":
            for statement in self.after_begin:
                super().execute(statement)
        return cursor


@pytest.fixture
def faulty() -> type[FaultyConnection]:
    class Connection(FaultyConnection):
        failures: ClassVar[dict[str, sqlite3.Error]] = {}
        after_begin: ClassVar[tuple[str, ...]] = ()
        roll_back_first: ClassVar[bool] = False
        opened: ClassVar[list[FaultyConnection]] = []

    return Connection


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "changepulse.db"


@pytest.fixture
def store(db_path: Path, faulty: type[FaultyConnection]) -> Iterator[SQLiteStore]:
    s = SQLiteStore.open(db_path, connection_factory=faulty)
    yield s
    s.close()


def start(store: SQLiteStore, run_id: str, now: datetime, repo_id: int) -> None:
    store.begin_run(
        repo_id, NewRun(run_id, RunKind.DAILY, now, mode=ReportMode.DISCOVERY, timezone="UTC")
    )


def another_writer_can_write(path: Path) -> bool:
    """True if no connection still holds the write lock (no transaction left open)."""
    conn = sqlite3.connect(path, isolation_level=None, timeout=0.2)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()
    return True


def stored_state(path: Path, repo_id: int, run_id: str) -> tuple[RunStatus | None, int, bool]:
    """(run status, stored commit count, checkpoint exists) read through a fresh store."""
    fresh = SQLiteStore.open(path)
    try:
        run = fresh.get_run(run_id)
        return (
            run.status if run else None,
            fresh.count_rows("commits"),
            fresh.get_checkpoint(repo_id, REF) is not None,
        )
    finally:
        fresh.close()


def good_result(repo: int, make_commit: CommitFactory, now: datetime) -> RunResult:
    return RunResult(
        repo,
        REF,
        (make_commit(1),),
        reported_shas=(sha_for(1),),
        checkpoint_sha=sha_for(1),
        collected_at=now,
    )


def unknown_reported_sha(repo: int, make_commit: CommitFactory, now: datetime) -> RunResult:
    """Reports a SHA that is never stored: a foreign-key violation."""
    return RunResult(
        repo,
        REF,
        (make_commit(1),),
        reported_shas=(sha_for(1), sha_for(99)),
        checkpoint_sha=sha_for(1),
        collected_at=now,
    )


# ---------------------------------------------------------------------------
# Finding 1: a failed COMMIT
# ---------------------------------------------------------------------------


class TestFailedCommit:
    def test_constraint_failure_at_commit_is_typed_rolled_back_and_recoverable(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        """Real SQLite: the violation is only detected by COMMIT.

        Before the fix the raw IntegrityError escaped, the transaction stayed open
        and the next ``begin_run`` failed with "cannot start a transaction within a
        transaction".
        """
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        faulty.after_begin = ("PRAGMA defer_foreign_keys = ON",)

        with pytest.raises(StorageError, match="could not commit") as info:
            store.complete_run("run-1", unknown_reported_sha(repo, make_commit, now), now)

        assert isinstance(info.value.__cause__, sqlite3.IntegrityError)
        assert "FOREIGN KEY" in str(info.value.__cause__)
        assert not faulty.opened[0].in_transaction
        assert another_writer_can_write(db_path)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.RUNNING, 0, False)

        # The same connection keeps working: a correct result completes the run.
        stats = store.complete_run("run-1", good_result(repo, make_commit, now), now)
        assert stats.checkpoint_moved
        start(store, "run-2", now, repo)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.COMPLETE, 1, True)

    def test_io_error_at_commit_rolls_back(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        io_error = sqlite3.OperationalError("disk I/O error")
        faulty.failures["COMMIT"] = io_error

        with pytest.raises(StorageError, match="could not commit") as info:
            store.complete_run("run-1", good_result(repo, make_commit, now), now)

        assert info.value.__cause__ is io_error
        assert not getattr(io_error, "__notes__", [])  # the rollback itself worked
        assert not faulty.opened[0].in_transaction
        assert another_writer_can_write(db_path)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.RUNNING, 0, False)

        faulty.failures.clear()
        store.complete_run("run-1", good_result(repo, make_commit, now), now)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.COMPLETE, 1, True)


# ---------------------------------------------------------------------------
# Finding 2: rollback after an error, including a rollback that fails
# ---------------------------------------------------------------------------


class TestRollback:
    def test_disk_full_keeps_the_original_error(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        """Real SQLITE_FULL: SQLite rolls the transaction back by itself.

        Before the fix our own ROLLBACK then failed with "no transaction is active"
        and that error replaced the disk-full error.
        """
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        conn = faulty.opened[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count = {pages}")  # no room for one more page
        commits = tuple(make_commit(n, body="x" * 4000) for n in range(1, 41))
        result = RunResult(repo, REF, commits, checkpoint_sha=sha_for(40), collected_at=now)

        with pytest.raises(StorageError, match="disk is full") as info:
            store.complete_run("run-1", result, now)

        cause = info.value.__cause__
        assert isinstance(cause, sqlite3.OperationalError)
        assert cause.sqlite_errorname == "SQLITE_FULL"
        assert "no transaction is active" not in str(info.value)
        assert not getattr(cause, "__notes__", [])
        assert not conn.in_transaction
        assert another_writer_can_write(db_path)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.RUNNING, 0, False)

        conn.execute("PRAGMA max_page_count = 1073741823")  # space again
        store.complete_run("run-1", result, now)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.COMPLETE, 40, True)

    def test_io_error_after_automatic_rollback_keeps_the_original_error(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        io_error = sqlite3.OperationalError("disk I/O error")
        faulty.failures["INSERT OR IGNORE INTO commits"] = io_error
        faulty.roll_back_first = True

        with pytest.raises(StorageError, match="disk I/O error") as info:
            store.complete_run("run-1", good_result(repo, make_commit, now), now)

        assert info.value.__cause__ is io_error
        assert not getattr(io_error, "__notes__", [])
        assert another_writer_can_write(db_path)
        faulty.failures.clear()
        store.complete_run("run-1", good_result(repo, make_commit, now), now)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.COMPLETE, 1, True)

    def test_failed_rollback_does_not_hide_the_original_error(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        """Before the fix the ROLLBACK error replaced the original one."""
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        io_error = sqlite3.OperationalError("disk I/O error")
        faulty.failures["INSERT OR IGNORE INTO commits"] = io_error
        faulty.failures["ROLLBACK"] = sqlite3.OperationalError("cannot rollback")

        with pytest.raises(StorageError, match="database error: disk I/O error") as info:
            store.complete_run("run-1", good_result(repo, make_commit, now), now)

        assert info.value.__cause__ is io_error
        assert io_error.__notes__ == ["ROLLBACK also failed: cannot rollback"]
        # The connection was closed, which discards the transaction and frees the lock.
        assert another_writer_can_write(db_path)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.RUNNING, 0, False)
        with pytest.raises(StorageError, match="no longer usable"):
            store.get_run("run-1")
        with pytest.raises(StorageError, match="no longer usable"):
            store.fail_run("run-1", "x", now)

    def test_failed_rollback_after_failed_commit(
        self,
        store: SQLiteStore,
        faulty: type[FaultyConnection],
        db_path: Path,
        now: datetime,
        make_commit: CommitFactory,
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        commit_error = sqlite3.OperationalError("disk I/O error")
        faulty.failures["COMMIT"] = commit_error
        faulty.failures["ROLLBACK"] = sqlite3.OperationalError("cannot rollback")

        with pytest.raises(StorageError, match="could not commit") as info:
            store.complete_run("run-1", good_result(repo, make_commit, now), now)

        assert info.value.__cause__ is commit_error
        assert commit_error.__notes__ == ["ROLLBACK also failed: cannot rollback"]
        assert another_writer_can_write(db_path)
        assert stored_state(db_path, repo, "run-1") == (RunStatus.RUNNING, 0, False)
        with pytest.raises(StorageError, match="no longer usable"):
            store.begin_run(repo, NewRun("run-2", RunKind.DAILY, now))

    def test_failed_rollback_keeps_a_non_database_error(
        self, store: SQLiteStore, faulty: type[FaultyConnection], now: datetime
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        faulty.failures["ROLLBACK"] = sqlite3.OperationalError("cannot rollback")

        with pytest.raises(StorageError, match="does not exist") as info:
            store.complete_run("nope", RunResult(repo, REF, collected_at=now), now)

        assert info.value.__notes__ == ["ROLLBACK also failed: cannot rollback"]


# ---------------------------------------------------------------------------
# Finding 3: open and corruption errors are StorageError
# ---------------------------------------------------------------------------


def damage_page(path: Path, page: int, *, keep_header: bool = False) -> None:
    data = bytearray(path.read_bytes())
    size = int.from_bytes(data[16:18], "big")
    begin = (page - 1) * size + (100 if keep_header else 0)
    data[begin : page * size] = b"\xa5" * (page * size - begin)
    path.write_bytes(bytes(data))


class TestOpenAndCorruption:
    def test_file_that_is_not_a_database(self, db_path: Path) -> None:
        """Before the fix a raw sqlite3.DatabaseError escaped."""
        db_path.parent.mkdir(mode=0o700)
        content = b"not a database\n" * 200
        db_path.write_bytes(content)
        db_path.chmod(0o644)

        with pytest.raises(StorageError, match="file is not a database") as info:
            SQLiteStore.open(db_path)

        assert isinstance(info.value.__cause__, sqlite3.DatabaseError)
        assert info.value.code == "storage_error"
        assert info.value.hint is not None and "--no-history" in info.value.hint
        assert db_path.read_bytes() == content  # never overwritten
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o644  # nor its permissions changed

    def test_damaged_schema_page_is_reported_on_open(self, db_path: Path, now: datetime) -> None:
        SQLiteStore.open(db_path).close()
        damage_page(db_path, 1, keep_header=True)

        with pytest.raises(StorageError, match="malformed") as info:
            SQLiteStore.open(db_path)

        assert isinstance(info.value.__cause__, sqlite3.DatabaseError)
        assert info.value.hint is not None and "move it aside" in info.value.hint

    def test_damaged_table_page_is_reported_on_read(self, db_path: Path, now: datetime) -> None:
        """Before the fix reads let a raw sqlite3.DatabaseError escape."""
        s = SQLiteStore.open(db_path)
        repo = s.ensure_repository("/work/a", "a", "sha1", now)
        start(s, "run-1", now, repo)
        s.close()
        conn = sqlite3.connect(db_path)
        root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'runs'").fetchone()[0]
        conn.close()
        damage_page(db_path, root)

        s = SQLiteStore.open(db_path)
        try:
            for read in (lambda: s.get_run("run-1"), lambda: s.list_runs(repo)):
                with pytest.raises(StorageError, match="malformed") as info:
                    read()
                assert isinstance(info.value.__cause__, sqlite3.DatabaseError)
        finally:
            s.close()

    def test_data_folder_that_cannot_be_created(self, tmp_path: Path) -> None:
        """Before the fix a raw OSError escaped."""
        (tmp_path / "data").write_text("a file where the data folder should be")

        with pytest.raises(StorageError, match="cannot create the data folder") as info:
            SQLiteStore.open(tmp_path / "data" / "changepulse.db")

        assert isinstance(info.value.__cause__, OSError)

    def test_database_error_while_opening_closes_the_connection(
        self, db_path: Path, faulty: type[FaultyConnection]
    ) -> None:
        io_error = sqlite3.OperationalError("disk I/O error")
        faulty.failures["PRAGMA journal_mode"] = io_error

        with pytest.raises(StorageError, match="disk I/O error") as info:
            SQLiteStore.open(db_path, connection_factory=faulty)

        assert info.value.__cause__ is io_error
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            faulty.opened[0].in_transaction  # noqa: B018 - touching a closed connection


# ---------------------------------------------------------------------------
# Finding 4: first_seen_at is the collection time
# ---------------------------------------------------------------------------


class TestFirstSeenAt:
    def test_first_seen_at_is_the_collection_time_not_the_finish_time(
        self, store: SQLiteStore, db_path: Path, now: datetime, make_commit: CommitFactory
    ) -> None:
        """Before the fix ``first_seen_at`` was the run's finish time."""
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        collected = now
        finished = now + timedelta(minutes=7)
        start(store, "run-1", now - timedelta(seconds=5), repo)
        result = RunResult(
            repo,
            REF,
            (make_commit(1),),
            reported_shas=(sha_for(1),),
            checkpoint_sha=sha_for(1),
            collected_at=collected,
        )
        store.complete_run("run-1", result, finished)

        conn = sqlite3.connect(db_path)
        first_seen = conn.execute("SELECT first_seen_at FROM commits").fetchone()[0]
        finished_at = conn.execute("SELECT finished_at FROM runs").fetchone()[0]
        updated_at = conn.execute("SELECT updated_at FROM checkpoints").fetchone()[0]
        conn.close()
        assert first_seen == "2026-12-21T18:30:00.000000Z"
        assert finished_at == updated_at == "2026-12-21T18:37:00.000000Z"

    def test_collection_time_must_be_utc(self, now: datetime) -> None:
        with pytest.raises(InvalidModelError, match="collected_at"):
            RunResult(1, REF, collected_at=now.replace(tzinfo=None))
        with pytest.raises(InvalidModelError, match="collected_at"):
            RunResult(1, REF, collected_at=now.astimezone(timezone(timedelta(hours=5, minutes=30))))
        with pytest.raises(TypeError):
            RunResult(1, REF)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Finding 6 and its security review: audit.jsonl is private and never redirected
# ---------------------------------------------------------------------------

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions and links")


@pytest.fixture
def permissive_umask() -> Iterator[None]:
    previous = os.umask(0o002)
    yield
    os.umask(previous)


@pytest.fixture
def victim(tmp_path: Path) -> Path:
    """A file outside the data folder that the audit log must never touch."""
    path = tmp_path / "elsewhere" / "notes.txt"
    path.parent.mkdir()
    path.write_bytes(b"precious\n")
    path.chmod(0o644)
    return path


def untouched(path: Path) -> bool:
    return path.read_bytes() == b"precious\n" and stat.S_IMODE(path.stat().st_mode) == 0o644


@posix_only
@pytest.mark.usefixtures("permissive_umask")
class TestAuditLogFile:
    @pytest.mark.parametrize("umask", [0o000, 0o002, 0o022, 0o077])
    def test_new_audit_log_and_folder_are_private(
        self, tmp_path: Path, now: datetime, umask: int
    ) -> None:
        """Before the fix the log was created 0664 under umask 002."""
        os.umask(umask)
        log = tmp_path / "data" / "audit.jsonl"
        NullStore(log).record_audit(now, "cli", "consent.grant", "/work/a", {})
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
        assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700

    def test_folder_and_file_stay_private_across_writes(
        self, tmp_path: Path, now: datetime
    ) -> None:
        log = tmp_path / "data" / "audit.jsonl"
        store = NullStore(log)
        for n in range(3):
            store.record_audit(now, "cli", f"action-{n}", "t", {})
        assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
        raw = log.read_bytes()
        assert raw.count(b"\n") == 3 and b"\r" not in raw

    def test_existing_audit_log_is_tightened_and_kept(self, tmp_path: Path, now: datetime) -> None:
        log = tmp_path / "audit.jsonl"
        log.write_text('{"earlier": true}\n', encoding="utf-8")
        log.chmod(0o664)
        NullStore(log).record_audit(now, "cli", "a", "t", {})
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
        assert log.read_text(encoding="utf-8").splitlines()[0] == '{"earlier": true}'

    def test_chmod_failure_is_a_storage_error_and_closes_the_file(
        self, tmp_path: Path, now: datetime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[int] = []
        real_open = os.open

        def recording_open(*args: Any, **kwargs: Any) -> int:
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd

        def refuse(fd: int, mode: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "open", recording_open)
        monkeypatch.setattr(os, "fchmod", refuse)
        with pytest.raises(StorageError, match="cannot secure the audit log") as info:
            NullStore(tmp_path / "audit.jsonl").record_audit(now, "cli", "a", "t", {})
        monkeypatch.undo()

        assert isinstance(info.value.__cause__, PermissionError)
        assert len(opened) == 1
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(opened[0])  # the descriptor was closed

    def test_folder_that_cannot_be_created(self, tmp_path: Path, now: datetime) -> None:
        (tmp_path / "data").write_text("a file where the folder should be")
        with pytest.raises(StorageError, match="cannot create the data folder") as info:
            NullStore(tmp_path / "data" / "audit.jsonl").record_audit(now, "cli", "a", "t", {})
        assert isinstance(info.value.__cause__, OSError)


@posix_only
class TestAuditLogIsNeverRedirected:
    """Before the fix each of these wrote to, or changed the mode of, another file."""

    def test_symlink_to_another_file_is_refused(
        self, tmp_path: Path, now: datetime, victim: Path
    ) -> None:
        log = tmp_path / "data" / "audit.jsonl"
        log.parent.mkdir(mode=0o700)
        log.symlink_to(victim)

        with pytest.raises(StorageError, match="is a symbolic link") as info:
            NullStore(log).record_audit(now, "cli", "a", "t", {})

        assert info.value.hint is not None and "move it aside" in info.value.hint
        assert untouched(victim)
        assert log.is_symlink() and log.readlink() == victim

    def test_dangling_symlink_creates_nothing(self, tmp_path: Path, now: datetime) -> None:
        log = tmp_path / "data" / "audit.jsonl"
        log.parent.mkdir(mode=0o700)
        target = tmp_path / "elsewhere.jsonl"
        log.symlink_to(target)

        with pytest.raises(StorageError, match="is a symbolic link"):
            NullStore(log).record_audit(now, "cli", "a", "t", {})

        assert not target.exists()

    def test_hard_link_to_another_file_is_refused(
        self, tmp_path: Path, now: datetime, victim: Path
    ) -> None:
        log = tmp_path / "data" / "audit.jsonl"
        log.parent.mkdir(mode=0o700)
        os.link(victim, log)

        with pytest.raises(StorageError, match="has 2 names"):
            NullStore(log).record_audit(now, "cli", "a", "t", {})

        assert untouched(victim)

    def test_fifo_is_refused_without_blocking(self, tmp_path: Path, now: datetime) -> None:
        """Before the fix opening a FIFO with no reader blocked forever."""
        log = tmp_path / "audit.jsonl"
        os.mkfifo(log, 0o600)

        def give_up(signum: int, frame: object) -> None:
            raise TimeoutError("record_audit blocked on a FIFO")

        previous = signal.signal(signal.SIGALRM, give_up)
        signal.alarm(5)
        try:
            with pytest.raises(StorageError, match="cannot open the audit log"):
                NullStore(log).record_audit(now, "cli", "a", "t", {})  # no reader
            reader = os.open(log, os.O_RDONLY | os.O_NONBLOCK)
            try:
                with pytest.raises(StorageError, match="not a regular file"):
                    NullStore(log).record_audit(now, "cli", "a", "t", {})  # with a reader
                assert os.read(reader, 100) == b""  # nothing was written into the FIFO
            finally:
                os.close(reader)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_folder_in_place_of_the_log_is_refused(self, tmp_path: Path, now: datetime) -> None:
        log = tmp_path / "audit.jsonl"
        log.mkdir()
        with pytest.raises(StorageError, match="cannot open the audit log"):
            NullStore(log).record_audit(now, "cli", "a", "t", {})

    def test_symlinked_data_folder_is_followed(self, tmp_path: Path, now: datetime) -> None:
        """Only the log's own name is protected: a data folder the user placed
        elsewhere through a symbolic link keeps working."""
        real = tmp_path / "real-data"
        real.mkdir(mode=0o700)
        (tmp_path / "data").symlink_to(real, target_is_directory=True)

        NullStore(tmp_path / "data" / "audit.jsonl").record_audit(now, "cli", "a", "t", {})

        assert stat.S_IMODE((real / "audit.jsonl").stat().st_mode) == 0o600
        assert stat.S_IMODE(real.stat().st_mode) == 0o700
