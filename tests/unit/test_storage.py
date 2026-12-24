"""Optional SQLite history and the no-history store."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from changepulse.config.paths import Paths
from changepulse.config.settings import StorageMode
from changepulse.models import (
    FileChange,
    FileStatus,
    HistoryUnavailableError,
    NewRun,
    ReportMode,
    RunKind,
    RunStatus,
    StorageError,
)
from changepulse.storage import NullStore, RunResult, SQLiteStore, open_store
from changepulse.storage.db import load_migrations, migrate, schema_version
from tests.conftest import CommitFactory, sha_for

REF = "refs/heads/main"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SQLiteStore]:
    s = SQLiteStore.open(tmp_path / "data" / "changepulse.db")
    yield s
    s.close()


def start(store: SQLiteStore, run_id: str, now: datetime, repo_id: int = 1) -> None:
    store.begin_run(repo_id, NewRun(run_id, RunKind.DAILY, now, mode=ReportMode.DISCOVERY, timezone="UTC"))


class TestMigrations:
    def test_packaged_migrations_are_contiguous(self) -> None:
        versions = [v for v, _ in load_migrations()]
        assert versions == list(range(1, len(versions) + 1))

    def test_fresh_database_reaches_latest(self, store: SQLiteStore, tmp_path: Path) -> None:
        conn = sqlite3.connect(tmp_path / "data" / "changepulse.db")
        assert schema_version(conn) == len(load_migrations())
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"repositories", "commits", "file_changes", "ref_commits", "checkpoints", "runs", "audit"} <= tables
        conn.close()

    def test_reopening_is_a_no_op(self, tmp_path: Path) -> None:
        path = tmp_path / "db.sqlite"
        SQLiteStore.open(path).close()
        SQLiteStore.open(path).close()
        conn = sqlite3.connect(path)
        assert schema_version(conn) == len(load_migrations())
        conn.close()

    def test_newer_database_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "db.sqlite"
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version = 999")
        conn.close()
        with pytest.raises(StorageError, match="newer than this"):
            SQLiteStore.open(path)

    def test_failed_migration_rolls_back_completely(self, tmp_path: Path) -> None:
        conn = sqlite3.connect(tmp_path / "db.sqlite", isolation_level=None)
        steps = [(1, "CREATE TABLE a (x INTEGER);"), (2, "CREATE TABLE b (y INTEGER); THIS IS NOT SQL;")]
        with pytest.raises(StorageError, match="migration 002"):
            migrate(conn, steps)
        assert schema_version(conn) == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert tables == {"a"}
        conn.close()

    def test_upgrade_from_version_one_keeps_data(self, tmp_path: Path) -> None:
        conn = sqlite3.connect(tmp_path / "db.sqlite", isolation_level=None)
        migrate(conn, [(1, "CREATE TABLE a (x INTEGER);")])
        conn.execute("INSERT INTO a VALUES (42)")
        migrate(conn, [(1, "CREATE TABLE a (x INTEGER);"), (2, "ALTER TABLE a ADD COLUMN y TEXT;")])
        assert conn.execute("SELECT x, y FROM a").fetchall() == [(42, None)]
        conn.close()

    @pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
    def test_database_file_is_private(self, store: SQLiteStore, tmp_path: Path) -> None:
        mode = stat.S_IMODE((tmp_path / "data" / "changepulse.db").stat().st_mode)
        assert mode == 0o600


class TestRepositories:
    def test_ensure_is_idempotent(self, store: SQLiteStore, now: datetime) -> None:
        a = store.ensure_repository("/work/a", "a", "sha1", now)
        assert store.ensure_repository("/work/a", "a", "sha1", now) == a
        assert store.ensure_repository("/work/b", "b", "sha1", now) != a
        assert store.count_rows("repositories") == 2


class TestRunsAndCheckpoints:
    def test_begin_then_complete_moves_checkpoint(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        assert store.get_run("run-1").status is RunStatus.RUNNING  # type: ignore[union-attr]
        assert store.get_checkpoint(repo, REF) is None

        commits = (make_commit(1), make_commit(2))
        changes = (FileChange(sha_for(2), 0, b"src/app.py", FileStatus.MODIFIED, 3, 1),)
        stats = store.complete_run(
            "run-1",
            RunResult(
                repo,
                REF,
                commits,
                changes,
                reported_shas=(sha_for(1), sha_for(2)),
                checkpoint_sha=sha_for(2),
                collected_at=now,
            ),
            now,
        )
        assert (stats.inserted_commits, stats.inserted_file_changes, stats.newly_reported) == (2, 1, 2)
        assert stats.checkpoint_moved
        checkpoint = store.get_checkpoint(repo, REF)
        assert checkpoint is not None and checkpoint.last_sha == sha_for(2) and checkpoint.run_id == "run-1"
        assert store.get_run("run-1").status is RunStatus.COMPLETE  # type: ignore[union-attr]
        assert store.reported_shas(repo, REF) == {sha_for(1), sha_for(2)}

    def test_same_range_twice_inserts_nothing(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory
    ) -> None:
        """An unchanged repository inserts nothing the second time."""
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        commits = (make_commit(1), make_commit(2))
        changes = (FileChange(sha_for(1), 0, b"a", FileStatus.ADDED, 1, 0),)
        result = RunResult(
            repo, REF, commits, changes, (sha_for(1), sha_for(2)), sha_for(2), collected_at=now
        )
        start(store, "run-1", now, repo)
        store.complete_run("run-1", result, now)
        counts = {t: store.count_rows(t) for t in ("commits", "file_changes", "ref_commits")}

        start(store, "run-2", now + timedelta(hours=1), repo)
        stats = store.complete_run("run-2", result, now + timedelta(hours=1))
        assert (stats.inserted_commits, stats.inserted_file_changes, stats.newly_reported) == (0, 0, 0)
        assert {t: store.count_rows(t) for t in counts} == counts

    def test_first_seen_is_never_overwritten(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory, tmp_path: Path
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        result = RunResult(
            repo, REF, (make_commit(1),), (), (sha_for(1),), sha_for(1), collected_at=now
        )
        start(store, "run-1", now, repo)
        store.complete_run("run-1", result, now)
        start(store, "run-2", now + timedelta(days=1), repo)
        store.complete_run("run-2", result, now + timedelta(days=1))
        conn = sqlite3.connect(tmp_path / "data" / "changepulse.db")
        first_seen_run = conn.execute("SELECT first_seen_run_id FROM commits").fetchone()[0]
        conn.close()
        assert first_seen_run == "run-1"

    def test_checkpoints_are_per_ref_and_per_repo(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory
    ) -> None:
        a = store.ensure_repository("/work/a", "a", "sha1", now)
        b = store.ensure_repository("/work/b", "b", "sha1", now)
        start(store, "ra", now, a)
        store.complete_run(
            "ra",
            RunResult(a, REF, (make_commit(1),), (), (sha_for(1),), sha_for(1), collected_at=now),
            now,
        )
        start(store, "rb", now, b)
        store.complete_run(
            "rb",
            RunResult(
                b,
                "refs/heads/dev",
                (make_commit(5),),
                (),
                (sha_for(5),),
                sha_for(5),
                collected_at=now,
            ),
            now,
        )
        assert store.get_checkpoint(a, REF).last_sha == sha_for(1)  # type: ignore[union-attr]
        assert store.get_checkpoint(a, "refs/heads/dev") is None
        assert store.get_checkpoint(b, "refs/heads/dev").last_sha == sha_for(5)  # type: ignore[union-attr]

    def test_error_inside_complete_rolls_back_everything(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory
    ) -> None:
        """A reported SHA that was never stored violates a foreign key: nothing may persist."""
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        bad = RunResult(
            repo,
            REF,
            (make_commit(1),),
            (),
            (sha_for(1), sha_for(99)),
            sha_for(1),
            collected_at=now,
        )
        with pytest.raises(StorageError):
            store.complete_run("run-1", bad, now)
        assert store.get_checkpoint(repo, REF) is None
        assert store.count_rows("commits") == 0
        assert store.get_run("run-1").status is RunStatus.RUNNING  # type: ignore[union-attr]

    def test_cannot_complete_twice_or_unknown(self, store: SQLiteStore, now: datetime) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "run-1", now, repo)
        store.complete_run("run-1", RunResult(repo, REF, collected_at=now), now)
        with pytest.raises(StorageError, match="not running"):
            store.complete_run("run-1", RunResult(repo, REF, collected_at=now), now)
        with pytest.raises(StorageError, match="does not exist"):
            store.complete_run("nope", RunResult(repo, REF, collected_at=now), now)

    def test_fail_never_downgrades_complete(self, store: SQLiteStore, now: datetime) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "done", now, repo)
        store.complete_run("done", RunResult(repo, REF, collected_at=now), now)
        store.fail_run("done", "late error", now)
        assert store.get_run("done").status is RunStatus.COMPLETE  # type: ignore[union-attr]
        start(store, "broken", now, repo)
        store.fail_run("broken", "boom", now)
        run = store.get_run("broken")
        assert run is not None and run.status is RunStatus.FAILED and run.error == "boom"

    def test_runs_with_status_and_files_missing(self, store: SQLiteStore, now: datetime) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        start(store, "r1", now, repo)
        start(store, "r2", now + timedelta(seconds=1), repo)
        store.complete_run("r2", RunResult(repo, REF, output_dir="/x", collected_at=now), now)
        assert [r.id for r in store.runs_with_status(repo, RunStatus.RUNNING)] == ["r1"]
        store.mark_files_missing("r2")
        assert store.get_run("r2").status is RunStatus.FILES_MISSING  # type: ignore[union-attr]
        assert [r.id for r in store.list_runs(repo)] == ["r1", "r2"]

    def test_paths_are_stored_as_exact_bytes(
        self, store: SQLiteStore, now: datetime, make_commit: CommitFactory, tmp_path: Path
    ) -> None:
        repo = store.ensure_repository("/work/a", "a", "sha1", now)
        raw = b"dir/\xff\xfe-new\nline\tname"
        start(store, "run-1", now, repo)
        store.complete_run(
            "run-1",
            RunResult(
                repo,
                REF,
                (make_commit(1),),
                (FileChange(sha_for(1), 0, raw, FileStatus.ADDED, None, None),),
                collected_at=now,
            ),
            now,
        )
        conn = sqlite3.connect(tmp_path / "data" / "changepulse.db")
        stored, binary = conn.execute("SELECT path_bytes, is_binary FROM file_changes").fetchone()
        conn.close()
        assert stored == raw and binary == 1

    def test_audit(self, store: SQLiteStore, now: datetime) -> None:
        store.record_audit(now, "cli", "consent.grant", "/work/a", {"permission": "P1"})
        assert store.count_rows("audit") == 1


class TestNullStore:
    def test_history_features_explain_themselves(self, tmp_path: Path, now: datetime) -> None:
        null = NullStore(tmp_path / "audit.jsonl")
        assert not null.keeps_history
        for call in (
            lambda: null.get_checkpoint(0, REF),
            lambda: null.list_runs(0),
            lambda: null.get_run("x"),
            lambda: null.reported_shas(0, REF),
        ):
            with pytest.raises(HistoryUnavailableError) as info:
                call()
            assert info.value.hint and "changepulse daily --date" in info.value.hint

    def test_runs_without_storing(self, tmp_path: Path, now: datetime) -> None:
        null = NullStore(tmp_path / "audit.jsonl")
        null.begin_run(0, NewRun("r", RunKind.RELEASE, now))
        stats = null.complete_run("r", RunResult(0, REF, collected_at=now), now)
        assert stats.inserted_commits == 0
        assert null.runs_with_status(0, RunStatus.RUNNING) == []
        assert not (tmp_path / "audit.jsonl").exists()

    def test_audit_is_append_only_jsonl(self, tmp_path: Path, now: datetime) -> None:
        log = tmp_path / "data" / "audit.jsonl"
        null = NullStore(log)
        null.record_audit(now, "cli", "a", "t", {})
        null.record_audit(now, "cli", "b", "t", {"k": "ü"})
        lines = log.read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["action"] for line in lines] == ["a", "b"]


class TestOpenStore:
    def test_selection(self, tmp_path: Path) -> None:
        paths = Paths(tmp_path / "c", tmp_path / "d")
        assert isinstance(open_store(StorageMode.NONE, paths), NullStore)
        assert isinstance(open_store(StorageMode.SQLITE, paths, no_history=True), NullStore)
        sqlite_store = open_store(StorageMode.SQLITE, paths)
        assert isinstance(sqlite_store, SQLiteStore) and paths.database_file.exists()
        sqlite_store.close()
