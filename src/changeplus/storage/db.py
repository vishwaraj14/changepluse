"""Optional local history in one SQLite file, and the no-history store.

The SQL for reports and checkpoints is here, that of the repository index in ``index.py``. Design
points:

* Python's built-in ``sqlite3``; no server. WAL journal, ``synchronous=FULL``,
  foreign keys on. Transactions are explicit (``BEGIN IMMEDIATE`` ... ``COMMIT``).
* Numbered migrations in ``migrations/NNN_name.sql``, tracked with
  ``PRAGMA user_version``. Each migration and its version bump commit together. A database that
  already has content is backed up first (``backup.py``).
* Idempotency: commits are keyed by ``(repo_id, sha)`` and inserted with
  ``INSERT OR IGNORE``, so storing the same range again inserts nothing.
* The checkpoint moves only inside :meth:`SQLiteStore.complete_run`, in the same
  transaction that marks the run complete.
* Every database failure surfaces as :class:`StorageError`, chained to the original
  ``sqlite3`` error (``__cause__``). A failed ``COMMIT`` or statement is rolled back
  and the connection stays usable. If the rollback itself fails, the original error is
  still the one raised (the rollback failure is attached as a note), the connection is
  closed so it releases its write lock, and the store refuses further work.
* The data folder, the database, its side files and the audit log are checked and
  kept private by :mod:`changeplus.storage.files` (see docs/architecture.md).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from changeplus.core.dates import format_utc, parse_utc
from changeplus.models import (
    Checkpoint,
    CollectionWarning,
    Commit,
    FileChange,
    HistoryUnavailableError,
    NewRun,
    Person,
    ReportMode,
    Run,
    RunKind,
    RunStatus,
    StorageError,
    require_utc,
    validate_sha,
)
from changeplus.storage.backup import back_up
from changeplus.storage.files import (
    append_private,
    ensure_private_dir,
    prepare_database_file,
    secure_database_files,
    verify_opened_database,
)

_MIGRATION_NAME = re.compile(r"(\d{3})_[a-z0-9_]+\.sql")
_SHA_PREFIX = re.compile(r"[0-9a-fA-F]{7,40}")
_OPEN_HINT = (
    "the file may be damaged or not a ChangePlus database: move it aside to start a "
    "new history, or run with --no-history"
)
_TABLES = frozenset(
    {"repositories", "runs", "commits", "file_changes", "ref_commits", "checkpoints", "audit"}
    | {"run_warnings"}
)


# ---------------------------------------------------------------------------
# Inputs and outputs of a completed run
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunResult:
    """Everything a completed run saves, in one transaction.

    ``collected_at`` is when the commits were read from Git. It becomes each new
    commit's ``first_seen_at``, which is why it is required.
    """

    repo_id: int
    ref_name: str
    commits: tuple[Commit, ...] = ()
    file_changes: tuple[FileChange, ...] = ()
    reported_shas: tuple[str, ...] = ()
    checkpoint_sha: str | None = None  # None leaves the checkpoint where it is
    output_dir: str | None = None
    clock_skew: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unreachable_shas: tuple[str, ...] = ()  # reported before, no longer on this ref
    warnings: tuple[CollectionWarning, ...] = ()
    collected_at: datetime = field(kw_only=True)

    def __post_init__(self) -> None:
        require_utc(self.collected_at, field_name="collected_at")
        for sha in self.reported_shas:
            validate_sha(sha, field_name="reported sha")
        if self.checkpoint_sha is not None:
            validate_sha(self.checkpoint_sha, field_name="checkpoint_sha")


@dataclass(frozen=True, slots=True)
class CompleteStats:
    inserted_commits: int = 0
    inserted_file_changes: int = 0
    newly_reported: int = 0
    checkpoint_moved: bool = False


@dataclass(frozen=True, slots=True)
class CommitQuery:
    """Which stored commits to find. ``text`` matches messages, paths and full or short SHAs."""

    text: str
    author: str | None = None
    start: datetime | None = None
    end: datetime | None = None  # not included
    limit: int = 20


@dataclass(frozen=True, slots=True)
class FoundCommit:
    sha: str
    subject: str
    author: str
    author_date: datetime
    matching_paths: tuple[str, ...]
    on_branch: bool  # False when later runs found that the history was rewritten without it


class Store(Protocol):
    """What the rest of ChangePlus needs from history storage."""

    @property
    def keeps_history(self) -> bool: ...

    def ensure_repository(
        self, root_path: str, display_name: str, object_format: str, now: datetime
    ) -> int: ...

    def begin_run(self, repo_id: int, run: NewRun) -> None: ...

    def complete_run(
        self, run_id: str, result: RunResult, finished_at: datetime
    ) -> CompleteStats: ...

    def fail_run(self, run_id: str, error: str, finished_at: datetime) -> None: ...

    def mark_files_missing(self, run_id: str) -> None: ...

    def get_checkpoint(self, repo_id: int, ref_name: str) -> Checkpoint | None: ...

    def get_run(self, run_id: str) -> Run | None: ...

    def list_runs(self, repo_id: int) -> list[Run]: ...

    def runs_with_status(self, repo_id: int, status: RunStatus) -> list[Run]: ...

    def reported_shas(self, repo_id: int, ref_name: str) -> frozenset[str]: ...

    def record_audit(
        self, at: datetime, actor: str, action: str, target: str, details: Mapping[str, Any]
    ) -> None: ...

    def find_repository(self, root_path: str) -> int | None: ...

    def count_commits(self, repo_id: int) -> int: ...

    def search_commits(self, repo_id: int, query: CommitQuery) -> list[FoundCommit]: ...

    def close(self) -> None: ...


# ---------------------------------------------------------------------------
# Rollback that never hides the original error
# ---------------------------------------------------------------------------


def _rollback_after(conn: sqlite3.Connection, original: BaseException) -> bool:
    """Roll back after ``original``. Returns ``False`` if a transaction is still open.

    SQLite may already have rolled back by itself (it can on SQLITE_FULL, SQLITE_IOERR,
    SQLITE_BUSY or SQLITE_NOMEM), so ``ROLLBACK`` is only issued when a transaction is
    open. A failing ``ROLLBACK`` is attached to ``original`` as a note, never raised.
    """
    if not conn.in_transaction:
        return True
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error as rollback_error:
        original.add_note(f"ROLLBACK also failed: {rollback_error}")
    return not conn.in_transaction


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------


def load_migrations() -> list[tuple[int, str]]:
    """Packaged migrations as ``(version, sql)``, checked to be numbered 1..N without gaps."""
    folder = resources.files("changeplus.storage") / "migrations"
    found: list[tuple[int, str]] = []
    for entry in folder.iterdir():
        match = _MIGRATION_NAME.fullmatch(entry.name)
        if match:
            found.append((int(match.group(1)), entry.read_text(encoding="utf-8")))
    found.sort()
    if [v for v, _ in found] != list(range(1, len(found) + 1)):
        raise StorageError("packaged migrations are not numbered 1..N without gaps")
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _check_version(current: int, latest: int) -> None:
    if current > latest:
        raise StorageError(
            f"the history database has schema version {current}, newer than this "
            f"ChangePlus supports ({latest})",
            hint="upgrade ChangePlus, or use --no-history",
        )


def migrate(
    conn: sqlite3.Connection, migrations: Sequence[tuple[int, str]] | None = None,
    before: Callable[[int], None] | None = None,
) -> int:  # fmt: skip
    """Bring the database up to the latest schema. Returns the resulting version.

    ``before`` is called with the present version if a database with content will be changed.
    """
    steps = list(migrations) if migrations is not None else load_migrations()
    latest = steps[-1][0] if steps else 0
    current = schema_version(conn)
    _check_version(current, latest)
    if before is not None and 0 < current < latest:
        before(current)
    for version, sql in steps:
        if version <= current:
            continue
        try:
            # One script: the migration and its version bump commit together or not at all.
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
        except sqlite3.Error as exc:
            if _rollback_after(conn, exc) and schema_version(conn) >= version:
                continue  # another program did it in the meantime
            raise StorageError(f"migration {version:03d} failed: {exc}") from exc
    return schema_version(conn)


def _upgrade(conn: sqlite3.Connection, path: Path) -> None:
    """``migrate``, with a backup first if there is something to lose."""
    made: list[Path] = []
    old = schema_version(conn)
    try:
        new = migrate(conn, before=lambda v: made.append(back_up(conn, path, f"schema{v}-")))
    except StorageError:
        for backup in made:  # the database is as it was, and every new attempt makes another
            backup.unlink(missing_ok=True)
        raise
    if made:
        details = {"from": old, "to": new, "backup": made[0].name}
        conn.execute(
            "INSERT INTO audit (at, actor, action, target, details) VALUES (?, ?, ?, ?, ?)",
            (format_utc(datetime.now(UTC)), "changeplus", "upgrade_database", path.name,
             json.dumps(details, sort_keys=True)),
        )  # fmt: skip


# ---------------------------------------------------------------------------
# SQLite store
# ---------------------------------------------------------------------------


def like_literal(text: str) -> str:
    """Match ``text`` literally in ``LIKE ... ESCAPE '!'``."""
    return text.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _opt_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _row_to_run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        repo_id=row["repo_id"],
        kind=RunKind(row["kind"]),
        status=RunStatus(row["status"]),
        started_at=parse_utc(row["started_at"]),
        finished_at=parse_utc(row["finished_at"]) if row["finished_at"] else None,
        mode=ReportMode(row["mode"]) if row["mode"] else None,
        report_date=date.fromisoformat(row["report_date"]) if row["report_date"] else None,
        timezone=row["timezone"],
        from_sha=row["from_sha"],
        to_sha=row["to_sha"],
        output_dir=row["output_dir"],
        error=row["error"],
    )


class SQLiteStore:
    """History in a local SQLite file. Use :meth:`open`; close with :meth:`close`."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._unusable: str | None = None

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        may_tighten_dir: bool = False,
        read_only: bool = False,
        connection_factory: type[sqlite3.Connection] = sqlite3.Connection,
    ) -> SQLiteStore:
        """Open (creating if needed) and migrate the history database.

        Every failure, including a damaged or foreign file, raises :class:`StorageError`.
        The data folder must be private: it is tightened to 0700 only if
        ``may_tighten_dir`` (ChangePlus chose its location), otherwise a folder open to
        other users is refused. The database and its side files must be regular files
        with one name, owned by the user; links are never followed. An existing file is
        made 0600 only after SQLite has read it, so a file that is not a database is
        never changed. ``connection_factory`` exists for fault-injection tests.

        With ``read_only`` the database keeps its schema version, SQLite refuses every change,
        and all reads see the same moment, even while another program writes.
        """
        ensure_private_dir(path.parent, may_tighten=may_tighten_dir)
        identity = prepare_database_file(path)
        try:
            conn = sqlite3.connect(
                path, isolation_level=None, timeout=10.0, factory=connection_factory
            )
        except sqlite3.Error as exc:
            raise StorageError(
                f"cannot open the history database {path}: {exc}", hint=_OPEN_HINT
            ) from exc
        try:
            verify_opened_database(conn, path, identity)  # before anything is written
            conn.row_factory = sqlite3.Row
            if read_only:
                conn.execute("PRAGMA query_only = ON")
                _check_version(schema_version(conn), len(load_migrations()))
                conn.execute("BEGIN")
            else:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = FULL")
                conn.execute("PRAGMA foreign_keys = ON")
                _upgrade(conn, path)
            secure_database_files(path, identity)
        except StorageError:
            conn.close()
            raise
        except sqlite3.Error as exc:
            conn.close()
            raise StorageError(
                f"cannot use the history database {path}: {exc}", hint=_OPEN_HINT
            ) from exc
        except BaseException:
            conn.close()
            raise
        return cls(conn)

    @property
    def keeps_history(self) -> bool:
        return True

    def close(self) -> None:
        self._conn.close()

    # -- transactions and reads ---------------------------------------------

    def _check_usable(self) -> None:
        if self._unusable is not None:
            raise StorageError(
                f"the history database connection is no longer usable: {self._unusable}",
                hint="open the history database again",
            )

    def _abandon(self, reason: str) -> None:
        """Give up on a connection whose rollback failed: closing releases its lock."""
        self._unusable = reason
        try:
            self._conn.close()  # closing discards the open transaction
        except sqlite3.Error as exc:  # pragma: no cover - close failing is not expected
            self._unusable = f"{reason}; close also failed: {exc}"

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self._check_usable()
        try:
            self._conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            raise StorageError(f"cannot start a database transaction: {exc}") from exc
        try:
            yield self._conn
        except BaseException as exc:
            if not _rollback_after(self._conn, exc):
                self._abandon(f"rollback failed after: {exc}")
            if isinstance(exc, sqlite3.Error):
                raise StorageError(f"database error: {exc}") from exc
            raise
        else:
            try:
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                if not _rollback_after(self._conn, exc):
                    self._abandon(f"rollback failed after a failed commit: {exc}")
                raise StorageError(f"could not commit to the history database: {exc}") from exc

    def read(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        self._check_usable()
        try:
            return self._conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"cannot read the history database: {exc}", hint=_OPEN_HINT) from exc

    def execute(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        """One statement that writes. Only for use inside ``transaction``."""
        assert self._conn.in_transaction  # noqa: S101 - a mistake in ChangePlus, not a user error
        return self._conn.execute(sql, tuple(params))

    def execute_all(self, sql: str, rows: Iterable[Sequence[object]]) -> None:
        assert self._conn.in_transaction  # noqa: S101
        self._conn.executemany(sql, rows)

    @staticmethod
    def is_sha(text: str) -> bool:
        """Whether it may be the start of a SHA. A short word such as "add" is not taken for one."""
        return _SHA_PREFIX.fullmatch(text) is not None

    # -- repositories -----------------------------------------------------

    def ensure_repository(
        self, root_path: str, display_name: str, object_format: str, now: datetime
    ) -> int:
        with self.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO repositories"
                " (root_path, display_name, object_format, created_at) VALUES (?, ?, ?, ?)",
                (root_path, display_name, object_format, format_utc(now)),
            )
            row = db.execute(
                "SELECT id FROM repositories WHERE root_path = ?", (root_path,)
            ).fetchone()
        return int(row["id"])

    def find_repository(self, root_path: str) -> int | None:
        rows = self.read("SELECT id FROM repositories WHERE root_path = ?", (root_path,))
        return int(rows[0]["id"]) if rows else None

    # -- stored commits -------------------------------------------------------

    def count_commits(self, repo_id: int) -> int:
        rows = self.read("SELECT COUNT(*) AS n FROM commits WHERE repo_id = ?", (repo_id,))
        return int(rows[0]["n"])

    def search_commits(self, repo_id: int, query: CommitQuery) -> list[FoundCommit]:
        """Stored commits that contain ``query.text``, newest author date first."""
        text = f"%{like_literal(query.text)}%"
        # A short word such as "add" is also hex, so only longer text is tried as a SHA.
        sha = f"{query.text.lower()}%" if _SHA_PREFIX.fullmatch(query.text) else ""
        paths = (
            "SELECT path_display FROM file_changes f WHERE f.repo_id = c.repo_id"
            " AND f.sha = c.sha AND path_display LIKE ? ESCAPE '!' ORDER BY seq"
        )
        where = (
            f"c.repo_id = ? AND (subject LIKE ? ESCAPE '!' OR body LIKE ? ESCAPE '!'"
            f" OR c.sha LIKE ? OR EXISTS ({paths}))"
        )
        params: list[Any] = [repo_id, text, text, sha, text]
        for bound, compare in ((query.start, ">="), (query.end, "<")):
            if bound is not None:
                where += f" AND author_date {compare} ?"
                params.append(format_utc(bound))
        # Only fixed text goes into the statement; everything from the user is a parameter.
        rows = self.read(
            "SELECT c.sha, subject, author_name, author_email, author_date,"  # noqa: S608
            " EXISTS (SELECT 1 FROM ref_commits r WHERE r.repo_id = c.repo_id AND r.sha = c.sha"
            " AND unreachable_since_run_id IS NULL) AS on_branch"
            f" FROM commits c WHERE {where} ORDER BY author_date DESC, c.sha",
            tuple(params),
        )
        found = [
            row for row in rows
            if query.author is None
            or Person(row["author_name"], row["author_email"]).is_called(query.author)
        ]  # fmt: skip
        return [
            FoundCommit(
                row["sha"], row["subject"], row["author_name"], parse_utc(row["author_date"]),
                tuple(p["path_display"] for p in self.read(
                    paths.replace("c.repo_id", "?").replace("c.sha", "?"),
                    (repo_id, row["sha"], text))),
                bool(row["on_branch"]),
            )
            for row in found[: query.limit]
        ]  # fmt: skip

    # -- runs ---------------------------------------------------------------

    def begin_run(self, repo_id: int, run: NewRun) -> None:
        """Record the run as ``running`` in its own transaction."""
        with self.transaction() as db:
            db.execute(
                "INSERT INTO runs (id, repo_id, kind, mode, report_date, timezone, from_sha,"
                " to_sha, status, schema_version, evidence_level, started_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)",
                (
                    run.id,
                    repo_id,
                    run.kind.value,
                    _opt_text(run.mode.value if run.mode else None),
                    run.report_date.isoformat() if run.report_date else None,
                    run.timezone,
                    run.from_sha,
                    run.to_sha,
                    run.schema_version,
                    run.evidence_level,
                    format_utc(run.started_at),
                ),
            )

    def complete_run(self, run_id: str, result: RunResult, finished_at: datetime) -> CompleteStats:
        """Save records, reported markers, checkpoint and status, atomically."""
        first_seen = format_utc(result.collected_at)
        finished = format_utc(finished_at)
        with self.transaction() as db:
            row = db.execute("SELECT status, repo_id FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise StorageError(f"run {run_id} does not exist")
            if row["status"] != RunStatus.RUNNING.value:
                raise StorageError(f"run {run_id} is {row['status']}, not running")
            if row["repo_id"] != result.repo_id:
                raise StorageError(f"run {run_id} belongs to another repository")

            inserted_commits = 0
            keep_files: set[str] = set()  # commits whose stored file list stays as it is
            for c in result.commits:
                cur = db.execute(
                    "INSERT OR IGNORE INTO commits (repo_id, sha, parents, author_name,"
                    " author_email, author_date, author_offset, committer_name, committer_email,"
                    " committer_date, committer_offset, subject, body, encoding, message_lossy,"
                    " first_seen_at, first_seen_run_id, clock_skew, incomplete)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        result.repo_id,
                        c.sha,
                        json.dumps(list(c.parents)),
                        c.author.name,
                        c.author.email,
                        format_utc(c.author_date.utc),
                        c.author_date.offset_minutes,
                        c.committer.name,
                        c.committer.email,
                        format_utc(c.committer_date.utc),
                        c.committer_date.offset_minutes,
                        c.subject,
                        c.body,
                        c.encoding,
                        int(c.message_lossy),
                        first_seen,
                        run_id,
                        json.dumps(list(result.clock_skew.get(c.sha, ()))),
                        json.dumps(list(c.incomplete)),
                    ),
                )
                inserted_commits += cur.rowcount
                if not cur.rowcount and not self._fill_in_evidence(db, result.repo_id, c):
                    keep_files.add(c.sha)

            inserted_changes = 0
            for f in result.file_changes:
                if f.sha in keep_files:
                    continue
                cur = db.execute(
                    "INSERT OR IGNORE INTO file_changes (repo_id, sha, seq, path_bytes,"
                    " path_display, old_path_bytes, status, insertions, deletions, is_binary,"
                    " stats_reliable) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        result.repo_id,
                        f.sha,
                        f.seq,
                        f.path_bytes,
                        f.path_display,
                        f.old_path_bytes,
                        f.status.value,
                        f.insertions,
                        f.deletions,
                        int(f.is_binary),
                        int(f.stats_reliable),
                    ),
                )
                inserted_changes += cur.rowcount

            for c in result.commits:
                db.execute(
                    "INSERT OR IGNORE INTO ref_commits (repo_id, ref_name, sha, first_seen_run_id)"
                    " VALUES (?, ?, ?, ?)",
                    (result.repo_id, result.ref_name, c.sha, run_id),
                )

            newly_reported = 0
            for sha in result.reported_shas:
                db.execute(
                    "INSERT OR IGNORE INTO ref_commits (repo_id, ref_name, sha, first_seen_run_id)"
                    " VALUES (?, ?, ?, ?)",
                    (result.repo_id, result.ref_name, sha, run_id),
                )
                cur = db.execute(
                    "UPDATE ref_commits SET reported_run_id = ? WHERE repo_id = ?"
                    " AND ref_name = ? AND sha = ? AND reported_run_id IS NULL",
                    (run_id, result.repo_id, result.ref_name, sha),
                )
                newly_reported += cur.rowcount

            db.executemany(
                "UPDATE ref_commits SET unreachable_since_run_id = ? WHERE repo_id = ?"
                " AND ref_name = ? AND sha = ? AND unreachable_since_run_id IS NULL",
                [(run_id, result.repo_id, result.ref_name, s) for s in result.unreachable_shas],
            )
            db.executemany(
                "INSERT INTO run_warnings (run_id, seq, code, message, details)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (run_id, seq, w.code, w.message, json.dumps(w.details, sort_keys=True))
                    for seq, w in enumerate(result.warnings)
                ],
            )

            moved = False
            if result.checkpoint_sha is not None:
                db.execute(
                    "INSERT INTO checkpoints (repo_id, ref_name, last_sha, run_id, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (repo_id, ref_name) DO UPDATE SET"
                    " last_sha = excluded.last_sha, run_id = excluded.run_id,"
                    " updated_at = excluded.updated_at",
                    (result.repo_id, result.ref_name, result.checkpoint_sha, run_id, finished),
                )
                moved = True

            db.execute(
                "UPDATE runs SET status = 'complete', finished_at = ?, output_dir = ? WHERE id = ?",
                (finished, result.output_dir, run_id),
            )
        return CompleteStats(inserted_commits, inserted_changes, newly_reported, moved)

    @staticmethod
    def _fill_in_evidence(db: sqlite3.Connection, repo_id: int, commit: Commit) -> bool:
        """The one change ever made to a stored commit: incomplete evidence becomes complete.

        Its file list is cleared so that the complete one can be stored. When it was first
        seen, and everything else, stays. Returns whether this applied.
        """
        if commit.incomplete:
            return False
        cur = db.execute(
            "UPDATE commits SET incomplete = '[]', parents = ?"
            " WHERE repo_id = ? AND sha = ? AND incomplete <> '[]'",
            (json.dumps(list(commit.parents)), repo_id, commit.sha),
        )
        if not cur.rowcount:
            return False
        db.execute("DELETE FROM file_changes WHERE repo_id = ? AND sha = ?", (repo_id, commit.sha))
        return True

    def run_warnings(self, run_id: str) -> list[CollectionWarning]:
        rows = self.read("SELECT * FROM run_warnings WHERE run_id = ? ORDER BY seq", (run_id,))
        return [CollectionWarning(r["code"], r["message"], json.loads(r["details"])) for r in rows]

    def fail_run(self, run_id: str, error: str, finished_at: datetime) -> None:
        """Mark a running run failed. A completed run is never downgraded."""
        with self.transaction() as db:
            db.execute(
                "UPDATE runs SET status = 'failed', error = ?, finished_at = ?"
                " WHERE id = ? AND status = 'running'",
                (error[:2000], format_utc(finished_at), run_id),
            )

    def mark_files_missing(self, run_id: str) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE runs SET status = 'files_missing' WHERE id = ? AND status = 'complete'",
                (run_id,),
            )

    def get_run(self, run_id: str) -> Run | None:
        rows = self.read("SELECT * FROM runs WHERE id = ?", (run_id,))
        return _row_to_run(rows[0]) if rows else None

    def list_runs(self, repo_id: int) -> list[Run]:
        rows = self.read(
            "SELECT * FROM runs WHERE repo_id = ? ORDER BY started_at, id", (repo_id,)
        )
        return [_row_to_run(r) for r in rows]

    def runs_with_status(self, repo_id: int, status: RunStatus) -> list[Run]:
        rows = self.read(
            "SELECT * FROM runs WHERE repo_id = ? AND status = ? ORDER BY started_at, id",
            (repo_id, status.value),
        )
        return [_row_to_run(r) for r in rows]

    # -- checkpoints and reported commits ------------------------------------

    def get_checkpoint(self, repo_id: int, ref_name: str) -> Checkpoint | None:
        rows = self.read(
            "SELECT * FROM checkpoints WHERE repo_id = ? AND ref_name = ?", (repo_id, ref_name)
        )
        if not rows:
            return None
        row = rows[0]
        return Checkpoint(
            repo_id=row["repo_id"],
            ref_name=row["ref_name"],
            last_sha=row["last_sha"],
            run_id=row["run_id"],
            updated_at=parse_utc(row["updated_at"]),
        )

    def reported_shas(self, repo_id: int, ref_name: str) -> frozenset[str]:
        rows = self.read(
            "SELECT sha FROM ref_commits WHERE repo_id = ? AND ref_name = ?"
            " AND reported_run_id IS NOT NULL",
            (repo_id, ref_name),
        )
        return frozenset(r["sha"] for r in rows)

    def count_rows(self, table: str) -> int:
        """Row count of one known table (used by tests)."""
        if table not in _TABLES:
            raise StorageError(f"unknown table {table!r}")
        return int(self.read(f"SELECT count(*) FROM {table}")[0][0])  # noqa: S608

    # -- audit ---------------------------------------------------------------

    def record_audit(
        self, at: datetime, actor: str, action: str, target: str, details: Mapping[str, Any]
    ) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO audit (at, actor, action, target, details) VALUES (?, ?, ?, ?, ?)",
                (format_utc(at), actor, action, target, json.dumps(dict(details), sort_keys=True)),
            )


# ---------------------------------------------------------------------------
# No-history store (storage = "none" or --no-history)
# ---------------------------------------------------------------------------

_NO_HISTORY_HINT = (
    "use changeplus daily --date YYYY-MM-DD, or changeplus summary, or set "
    'storage = "sqlite" in config.toml'
)


class NullStore:
    """Stores nothing. Features that need history raise :class:`HistoryUnavailableError`.

    Audit entries go to an append-only ``audit.jsonl``, readable only by
    the owner (0600) like the SQLite file, in the same private data folder. The log
    is written only if it is a private regular file with one name; links are never
    followed (:func:`changeplus.storage.files.append_private`).
    """

    def __init__(self, audit_log: Path, *, may_tighten_dir: bool = False) -> None:
        self._audit_log = audit_log
        self._may_tighten_dir = may_tighten_dir

    @property
    def keeps_history(self) -> bool:
        return False

    def close(self) -> None:
        return None

    def ensure_repository(
        self, root_path: str, display_name: str, object_format: str, now: datetime
    ) -> int:
        return 0

    def find_repository(self, root_path: str) -> int | None:
        return None

    def count_commits(self, repo_id: int) -> int:
        return 0

    def search_commits(self, repo_id: int, query: CommitQuery) -> list[FoundCommit]:
        raise HistoryUnavailableError(
            "search needs local history, which is turned off", hint=_NO_HISTORY_HINT
        )

    def begin_run(self, repo_id: int, run: NewRun) -> None:
        return None

    def complete_run(self, run_id: str, result: RunResult, finished_at: datetime) -> CompleteStats:
        return CompleteStats()

    def fail_run(self, run_id: str, error: str, finished_at: datetime) -> None:
        return None

    def mark_files_missing(self, run_id: str) -> None:
        return None

    def get_checkpoint(self, repo_id: int, ref_name: str) -> Checkpoint | None:
        raise HistoryUnavailableError(
            "discovery mode and checkpoints need local history, which is turned off",
            hint=_NO_HISTORY_HINT,
        )

    def get_run(self, run_id: str) -> Run | None:
        raise HistoryUnavailableError("report history is turned off", hint=_NO_HISTORY_HINT)

    def list_runs(self, repo_id: int) -> list[Run]:
        raise HistoryUnavailableError("report history is turned off", hint=_NO_HISTORY_HINT)

    def runs_with_status(self, repo_id: int, status: RunStatus) -> list[Run]:
        return []  # nothing to recover

    def reported_shas(self, repo_id: int, ref_name: str) -> frozenset[str]:
        raise HistoryUnavailableError(
            "late-arrival detection needs local history, which is turned off",
            hint=_NO_HISTORY_HINT,
        )

    def record_audit(
        self, at: datetime, actor: str, action: str, target: str, details: Mapping[str, Any]
    ) -> None:
        entry = {
            "at": format_utc(at),
            "actor": actor,
            "action": action,
            "target": target,
            "details": dict(details),
        }
        line = json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n"
        ensure_private_dir(self._audit_log.parent, may_tighten=self._may_tighten_dir)
        append_private(self._audit_log, line.encode("utf-8"))
