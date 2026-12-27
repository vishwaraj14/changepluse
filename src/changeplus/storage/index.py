"""The SQL of the repository index: commits, files, symbols, related tests and groups by branch.

``core/indexing.py`` decides what is stored. A method that writes must be called inside
``transaction()``, so that one step of the work is stored completely or not at all.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import datetime

from changeplus.analysis.grouping import Reason
from changeplus.analysis.related_tests import Related
from changeplus.analysis.symbols import SymbolChange, SymbolStatus, outside
from changeplus.analysis.syntax import Symbol
from changeplus.collectors.patches import Hunk
from changeplus.core.changes import CommitAnalysis, FileAnalysis, Level
from changeplus.core.dates import format_utc, parse_utc
from changeplus.models import (
    Commit,
    FileChange,
    FileStatus,
    GitTimestamp,
    IncompleteReason,
    Person,
    StorageError,
)
from changeplus.storage.db import SQLiteStore, like_literal
from changeplus.storage.index_reader import BranchReader

_MANY = 500  # values in one statement; old versions of SQLite allow 999

Pair = tuple[int, int]
"""The positions of two commits on a branch, the older one first."""


@dataclass(frozen=True, slots=True)
class IndexedRef:
    id: int
    name: str
    tip: str
    total: int
    stored: int
    refreshed_at: datetime

    @property
    def complete(self) -> bool:
        return self.stored == self.total


@dataclass(frozen=True, slots=True)
class Known:
    """What decides whether a stored commit has to be read again."""

    id: int
    code_state: str
    incomplete: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IndexQuery:
    """``words`` must all be found in a commit. ``where`` limits them to ``message``, ``files`` or
    ``symbols``. Symbols are only searched if ``code``."""

    words: tuple[str, ...]
    code: bool
    where: str | None = None
    author: str | None = None
    start: datetime | None = None
    end: datetime | None = None  # not included
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True, slots=True)
class FoundFile:
    path: str
    old_path: str | None
    status: str


@dataclass(frozen=True, slots=True)
class FoundSymbol:
    path: str
    name: str
    kind: str
    status: str


@dataclass(frozen=True, slots=True)
class FoundTest:
    path: str
    confidence: str


@dataclass(frozen=True, slots=True)
class FoundGroup:
    label: str
    commits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IndexedCommit:
    """``files`` and ``symbols`` are those that contain a word of the search, and ``message`` is
    whether the message does."""

    sha: str
    subject: str
    author: str
    author_date: datetime
    files: tuple[FoundFile, ...]
    symbols: tuple[FoundSymbol, ...]
    tests: tuple[FoundTest, ...]
    group: FoundGroup | None
    message: bool


def _marks(values: Sequence[object]) -> str:
    return ",".join("?" * len(values))


def _shown(path: bytes | None) -> str | None:
    return None if path is None else path.decode("utf-8", "backslashreplace")


def _parts(values: Iterable[int]) -> Iterable[list[int]]:
    listed = list(values)
    return (listed[i : i + _MANY] for i in range(0, len(listed), _MANY))


def _lines(symbol: Symbol | None) -> tuple[int | None, int | None]:
    return (symbol.first_line, symbol.last_line) if symbol else (None, None)


def _symbol(row: sqlite3.Row) -> SymbolChange:
    def side(first: int | None, last: int | None, head: str) -> Symbol | None:
        if first is None or last is None:
            return None
        return Symbol(row["name"], row["kind"], first, last, head, "")

    return SymbolChange(
        SymbolStatus(row["status"]), side(row["old_first"], row["old_last"], ""),
        side(row["new_first"], row["new_last"], "changed" if row["declaration_changed"] else ""),
    )  # fmt: skip


def _file(sha: str, row: sqlite3.Row, symbols: tuple[SymbolChange, ...]) -> FileAnalysis:
    hunks = tuple(Hunk(*h) for h in json.loads(row["hunks"]))
    level = Level(row["level"])
    change = FileChange(
        sha, row["seq"], row["path_bytes"], FileStatus(row["status"]), row["insertions"],
        row["deletions"], row["old_path_bytes"], bool(row["stats_reliable"]),
    )  # fmt: skip
    return FileAnalysis(
        change, level, row["language"], hunks, symbols,
        outside(hunks, symbols) if level is Level.SYNTAX else (),
        tuple(json.loads(row["limitations"])),
    )  # fmt: skip


class RepositoryIndex:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store
        self._read = store.read
        self._text = bool(self._read("SELECT 1 FROM sqlite_master WHERE name = 'index_text'"))
        self._can_search_text = self._text and self._works()

    def _works(self) -> bool:
        """The table can exist although this SQLite has no FTS5, if another Python made it."""
        try:
            self._read("SELECT rowid FROM index_text LIMIT 1")
        except StorageError:
            return False
        return True

    def transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        return self._store.transaction()

    def _write(self, sql: str, *params: object) -> sqlite3.Cursor:
        return self._store.execute(sql, params)

    def _write_all(self, sql: str, rows: Iterable[Sequence[object]]) -> None:
        self._store.execute_all(sql, rows)

    # -- text search ----------------------------------------------------------------------

    def require_text_search(self) -> None:
        """Stop before a change that the search table could not follow."""
        if self._text and not self._can_search_text:
            raise StorageError(
                "the index was made with a Python whose SQLite has text search (FTS5), and this "
                "one has not", hint="run ChangePlus with the Python that made the index",
            )  # fmt: skip

    def prepare_text_search(self) -> None:
        """Make the search table if this SQLite can. Searching works without it, but slower.

        It is not part of the numbered migrations, because one that fails would lock users out of
        their reports.
        """
        self.require_text_search()
        if self._text:
            return
        try:
            with self.transaction():
                # Three letters at a time, so that any part of a word is found, as with LIKE.
                # No copy of the text is kept.
                self._write(
                    "CREATE VIRTUAL TABLE index_text USING fts5"
                    "(message, paths, symbols, content='', tokenize='trigram')"
                )
                self._add_text(r["id"] for r in self._read("SELECT id FROM index_commits"))
        except StorageError as exc:
            if "fts5" in exc.message or "trigram" in exc.message:
                return
            raise
        self._text = self._can_search_text = True

    def _text_rows(self, ids: Iterable[int]) -> Iterable[tuple[int, str, str, str]]:
        """Made only from what is stored, because removing a row needs the exact text again."""
        for part in _parts(ids):
            texts: dict[int, tuple[list[str], list[str], list[str]]] = {
                r["id"]: ([r["body"]], [], []) for r in self._read(
                f"SELECT id, body FROM index_commits WHERE id IN ({_marks(part)})", tuple(part)  # noqa: S608
            )}  # fmt: skip
            for r in self._read(
                "SELECT commit_id, path, old_path FROM index_files"  # noqa: S608
                f" WHERE commit_id IN ({_marks(part)}) ORDER BY commit_id, seq", tuple(part)
            ):  # fmt: skip
                texts[r["commit_id"]][1].extend(p for p in (r["path"], r["old_path"]) if p)
            for r in self._read(
                "SELECT commit_id, name FROM index_symbols"  # noqa: S608
                f" WHERE commit_id IN ({_marks(part)}) ORDER BY commit_id, file_seq, seq",
                tuple(part),
            ):
                texts[r["commit_id"]][2].append(r["name"])
            for key, columns in texts.items():
                message, paths, symbols = ("\n".join(c) for c in columns)
                yield key, message, paths, symbols

    def _add_text(self, ids: Iterable[int]) -> None:
        self._write_all("INSERT INTO index_text (rowid, message, paths, symbols)"
                        " VALUES (?, ?, ?, ?)", list(self._text_rows(ids)))  # fmt: skip

    # -- repositories, worktrees and branches ---------------------------------------------

    def repository(self, common_dir: str) -> tuple[int, int] | None:
        """Its number and the format of its index."""
        rows = self._read(
            "SELECT id, format FROM index_repositories WHERE common_dir = ?", (common_dir,)
        )
        return (rows[0]["id"], rows[0]["format"]) if rows else None

    def set_repository(self, common_dir: str, number: int, now: datetime) -> int:
        self._write(
            "INSERT INTO index_repositories (common_dir, format, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT (common_dir) DO UPDATE SET format = excluded.format,"
            " created_at = excluded.created_at", common_dir, number, format_utc(now),
        )  # fmt: skip
        found = self.repository(common_dir)
        assert found is not None  # noqa: S101 - just written
        return found[0]

    def clear(self, repo_id: int) -> None:
        self._write("DELETE FROM index_refs WHERE repo_id = ?", repo_id)
        self.remove_unused(repo_id)

    def delete_repository(self, repo_id: int) -> None:
        self.clear(repo_id)
        self._write("DELETE FROM index_repositories WHERE id = ?", repo_id)

    def set_worktree(self, root: str, repo_id: int, ref_id: int | None) -> None:
        self._write(
            "INSERT INTO index_worktrees (root_path, repo_id, ref_id) VALUES (?, ?, ?)"
            " ON CONFLICT (root_path) DO UPDATE SET repo_id = excluded.repo_id,"
            " ref_id = excluded.ref_id", root, repo_id, ref_id,
        )  # fmt: skip

    def worktrees(self, repo_id: int) -> list[str]:
        return [r["root_path"] for r in self._read(
            "SELECT root_path FROM index_worktrees WHERE repo_id = ?", (repo_id,)
        )]  # fmt: skip

    def delete_worktree(self, root: str) -> None:
        self._write("DELETE FROM index_worktrees WHERE root_path = ?", root)

    def refs(self, repo_id: int) -> dict[str, IndexedRef]:
        rows = self._read(
            "SELECT r.*, (SELECT count(*) FROM index_ref_commits c WHERE c.ref_id = r.id) AS stored"
            " FROM index_refs r WHERE repo_id = ? ORDER BY name", (repo_id,)
        )  # fmt: skip
        return {
            r["name"]: IndexedRef(r["id"], r["name"], r["tip"], r["total"], r["stored"],
                                  parse_utc(r["refreshed_at"]))
            for r in rows
        }  # fmt: skip

    def refs_in_use(self, repo_id: int, *, except_root: str) -> set[str]:
        """The branches that other worktrees had when they were indexed."""
        return {r["name"] for r in self._read(
            "SELECT name FROM index_worktrees w JOIN index_refs r ON r.id = w.ref_id"
            " WHERE w.repo_id = ? AND root_path <> ?", (repo_id, except_root)
        )}  # fmt: skip

    def set_ref(self, repo_id: int, name: str, tip: str, total: int, now: datetime) -> int:
        self._write(
            "INSERT INTO index_refs (repo_id, name, tip, total, refreshed_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (repo_id, name) DO UPDATE SET"
            " tip = excluded.tip, total = excluded.total, refreshed_at = excluded.refreshed_at",
            repo_id, name, tip, total, format_utc(now),
        )  # fmt: skip
        return int(self._read("SELECT id FROM index_refs WHERE repo_id = ? AND name = ?",
                              (repo_id, name))[0]["id"])  # fmt: skip

    def delete_ref(self, ref_id: int) -> None:
        self._write("DELETE FROM index_refs WHERE id = ?", ref_id)

    def cut(self, ref_id: int, *, commits: int, reasons: int) -> None:
        """Keep the first ``commits`` of a branch, and the reasons of the first ``reasons``."""
        self._write("DELETE FROM index_ref_commits WHERE ref_id = ? AND position >= ?",
                    ref_id, commits)  # fmt: skip
        self._write("DELETE FROM index_reasons WHERE ref_id = ? AND second >= ?", ref_id, reasons)

    def cut_all(self, ref_id: int) -> None:
        self.cut(ref_id, commits=0, reasons=0)
        self._write("DELETE FROM index_groups WHERE ref_id = ?", ref_id)

    def copy_start(self, source: int, target: int, *, commits: int, reasons: int) -> None:
        self._write(
            "INSERT INTO index_ref_commits (ref_id, position, commit_id) SELECT ?, position,"
            " commit_id FROM index_ref_commits WHERE ref_id = ? AND position < ?",
            target, source, commits,
        )  # fmt: skip
        self._write(
            "INSERT INTO index_reasons SELECT ?, second, first, seq, code, kind, strong, text,"
            " details, linked FROM index_reasons WHERE ref_id = ? AND second < ?",
            target, source, reasons,
        )  # fmt: skip

    def order(self, ref_id: int) -> list[str]:
        return [r["sha"] for r in self._read(
            "SELECT sha FROM index_ref_commits r JOIN index_commits c ON c.id = commit_id"
            " WHERE ref_id = ? ORDER BY position", (ref_id,)
        )]  # fmt: skip

    def add_positions(self, ref_id: int, first: int, commits: Sequence[int]) -> None:
        self._write_all(
            "INSERT INTO index_ref_commits (ref_id, position, commit_id) VALUES (?, ?, ?)",
            [(ref_id, first + i, commit) for i, commit in enumerate(commits)],
        )

    # -- commits ----------------------------------------------------------------------------

    def known(self, repo_id: int) -> dict[str, Known]:
        return {
            r["sha"]: Known(r["id"], r["code_state"], tuple(json.loads(r["incomplete"])))
            for r in self._read("SELECT id, sha, code_state, incomplete FROM index_commits"
                                " WHERE repo_id = ?", (repo_id,))
        }  # fmt: skip

    def refs_with(self, ids: Iterable[int]) -> set[int]:
        return {
            r["ref_id"] for part in _parts(ids) for r in self._read(
                "SELECT DISTINCT ref_id FROM index_ref_commits"  # noqa: S608
                f" WHERE commit_id IN ({_marks(part)})", tuple(part))
        }  # fmt: skip

    def add_commit(self, repo_id: int, item: CommitAnalysis, tests: Related, state: str) -> int:
        c = item.commit
        cursor = self._write(
            "INSERT INTO index_commits (repo_id, sha, parents, author_name, author_email,"
            " author_date, author_offset, committer_name, committer_email, committer_date,"
            " committer_offset, subject, body, incomplete, code_state, tests_searched,"
            " tests_unread)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            repo_id, c.sha, json.dumps(c.parents), c.author.name, c.author.email,
            format_utc(c.author_date.utc), c.author_date.offset_minutes, c.committer.name,
            c.committer.email, format_utc(c.committer_date.utc), c.committer_date.offset_minutes,
            c.subject, c.body, json.dumps(c.incomplete), state, int(tests.searched), tests.unread,
        )  # fmt: skip
        key = cursor.lastrowid
        assert key is not None  # noqa: S101 - a row was inserted
        self._write_all(
            "INSERT INTO index_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (key, f.file.seq, f.file.path_bytes, f.file.path_display, f.file.old_path_bytes,
                 _shown(f.file.old_path_bytes),
                 f.file.status.value, f.file.insertions, f.file.deletions,
                 int(f.file.stats_reliable), f.level.value, f.language,
                 json.dumps([[h.old_start, h.old_count, h.new_start, h.new_count]
                             for h in f.hunks], separators=(",", ":")),
                 json.dumps(f.limitations))
                for f in item.files
            ],
        )  # fmt: skip
        self._write_all(
            "INSERT INTO index_symbols VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (key, f.file.seq, n, s.symbol.name, s.symbol.kind, s.status.value,
                 int(s.declaration_changed), *_lines(s.old), *_lines(s.new))
                for f in item.files for n, s in enumerate(f.symbols)
            ],
        )  # fmt: skip
        self._write_all(
            "INSERT INTO index_tests VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (key, n, t.path, t.confidence.value, int(t.changed_too), int(t.before),
                 json.dumps([asdict(r) for r in t.reasons]))
                for n, t in enumerate(tests.tests)
            ],
        )  # fmt: skip
        return key

    def index_text_of(self, ids: Sequence[int]) -> None:
        if self._text:
            self._add_text(ids)

    def delete_commits(self, ids: Iterable[int]) -> None:
        for part in _parts(ids):
            if self._text:
                self._write_all(
                    "INSERT INTO index_text (index_text, rowid, message, paths, symbols)"
                    " VALUES ('delete', ?, ?, ?, ?)", list(self._text_rows(part)),
                )  # fmt: skip
            self._write(f"DELETE FROM index_commits WHERE id IN ({_marks(part)})", *part)  # noqa: S608

    def remove_unused(self, repo_id: int) -> int:
        """Delete the commits that no indexed branch has any more."""
        unused = [r["id"] for r in self._read(
            "SELECT id FROM index_commits c WHERE repo_id = ? AND NOT EXISTS"
            " (SELECT 1 FROM index_ref_commits r WHERE r.commit_id = c.id)", (repo_id,)
        )]  # fmt: skip
        self.delete_commits(unused)
        return len(unused)

    def load(self, ids: Sequence[int]) -> list[CommitAnalysis]:
        """Stored commits, in the order of ``ids``. Checksums of the code are not kept."""
        found: dict[int, CommitAnalysis] = {}
        for part in _parts(ids):
            some = tuple(part)
            symbols: dict[tuple[int, int], list[SymbolChange]] = {}
            for r in self._read(
                f"SELECT * FROM index_symbols WHERE commit_id IN ({_marks(part)})"  # noqa: S608
                " ORDER BY commit_id, file_seq, seq", some
            ):  # fmt: skip
                symbols.setdefault((r["commit_id"], r["file_seq"]), []).append(_symbol(r))
            files: dict[int, list[sqlite3.Row]] = {}
            for r in self._read(
                f"SELECT * FROM index_files WHERE commit_id IN ({_marks(part)})"  # noqa: S608
                " ORDER BY commit_id, seq", some
            ):  # fmt: skip
                files.setdefault(r["commit_id"], []).append(r)
            for r in self._read(
                f"SELECT * FROM index_commits WHERE id IN ({_marks(part)})", some  # noqa: S608
            ):
                commit = Commit(
                    r["sha"], tuple(json.loads(r["parents"])),
                    Person(r["author_name"], r["author_email"]),
                    GitTimestamp(parse_utc(r["author_date"]), r["author_offset"]),
                    Person(r["committer_name"], r["committer_email"]),
                    GitTimestamp(parse_utc(r["committer_date"]), r["committer_offset"]),
                    r["subject"], r["body"],
                    incomplete=tuple(map(IncompleteReason, json.loads(r["incomplete"]))),
                )  # fmt: skip
                found[r["id"]] = CommitAnalysis(commit, tuple(
                    _file(r["sha"], f, tuple(symbols.get((r["id"], f["seq"]), ())))
                    for f in files.get(r["id"], ())
                ))  # fmt: skip
        return [found[i] for i in ids]

    # -- reasons and groups -------------------------------------------------------------------

    def links(self, ref_id: int) -> dict[Pair, tuple[bool, ...]]:
        """The connected pairs, with the strength of each of their reasons."""
        found: dict[Pair, tuple[bool, ...]] = {}
        for r in self._read(
            "SELECT first, second, strong FROM index_reasons WHERE ref_id = ? AND linked"
            " ORDER BY second, first, seq", (ref_id,)
        ):  # fmt: skip
            pair = (r["first"], r["second"])
            found[pair] = (*found.get(pair, ()), bool(r["strong"]))
        return found

    def reasons(
        self, ref_id: int, first: int, end: int, codes: Sequence[str]
    ) -> list[tuple[int, int, Reason]]:
        """The reasons with one of ``codes`` whose newer commit is at ``first`` or up to ``end``."""
        return [
            (r["first"], r["second"],
             Reason(r["code"], r["kind"], bool(r["strong"]), r["text"], json.loads(r["details"])))
            for r in self._read(
                "SELECT * FROM index_reasons WHERE ref_id = ? AND second >= ? AND second < ?"  # noqa: S608
                f" AND code IN ({_marks(codes)}) ORDER BY second, first, seq",
                (ref_id, first, end, *codes),
            )
        ]  # fmt: skip

    def add_reasons(
        self, ref_id: int, reasons: Mapping[Pair, tuple[bool, Sequence[Reason]]]
    ) -> None:
        self._write_all(
            "INSERT INTO index_reasons VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (ref_id, second, first, n, r.code, r.kind, int(r.strong), r.text,
                 json.dumps(dict(r.details)), int(linked))
                for (first, second), (linked, found) in reasons.items() for n, r in enumerate(found)
            ],
        )  # fmt: skip

    def delete_groups(self, ref_id: int, positions: Iterable[int]) -> None:
        """Every group with a commit at one of ``positions``."""
        for part in _parts(positions):
            self._write(
                "DELETE FROM index_groups WHERE id IN (SELECT group_id FROM index_group_commits"  # noqa: S608
                f" WHERE ref_id = ? AND position IN ({_marks(part)}))", ref_id, *part
            )  # fmt: skip

    def add_group(self, ref_id: int, label: str, positions: Sequence[int]) -> None:
        key = self._write("INSERT INTO index_groups (ref_id, label) VALUES (?, ?)",
                          ref_id, label).lastrowid  # fmt: skip
        self._write_all("INSERT INTO index_group_commits VALUES (?, ?, ?)",
                        [(key, ref_id, p) for p in positions])  # fmt: skip

    def commits_at(self, ref_id: int, positions: Sequence[int]) -> list[int]:
        found = {
            r["position"]: int(r["commit_id"]) for part in _parts(positions) for r in self._read(
                "SELECT position, commit_id FROM index_ref_commits"  # noqa: S608
                f" WHERE ref_id = ? AND position IN ({_marks(part)})", (ref_id, *part))
        }  # fmt: skip
        return [found[p] for p in positions]

    def on_branch(self, ref_id: int) -> BranchReader:
        return BranchReader(self._read, ref_id)

    # -- questions ------------------------------------------------------------------------------

    def totals(self, repo_id: int) -> dict[str, int]:
        """How much is stored for a repository."""
        tables = {
            "commits": "SELECT count(*) FROM index_commits WHERE repo_id = ?",
            "files": "SELECT count(*) FROM index_files JOIN index_commits c ON c.id = commit_id"
            " WHERE repo_id = ?",
            "symbols": "SELECT count(*) FROM index_symbols JOIN index_commits c ON c.id = commit_id"
            " WHERE repo_id = ?",
            "tests": "SELECT count(*) FROM index_tests JOIN index_commits c ON c.id = commit_id"
            " WHERE repo_id = ?",
            "groups": "SELECT count(*) FROM index_groups JOIN index_refs r ON r.id = ref_id"
            " WHERE repo_id = ?",
            "without_code": "SELECT count(*) FROM index_commits WHERE repo_id = ?"
            " AND code_state <> 'read'",
        }
        return {name: int(self._read(sql, (repo_id,))[0][0]) for name, sql in tables.items()}

    def _word(self, word: str, columns: Mapping[str, str]) -> tuple[str, list[object]]:
        """The condition for one word, and its parameters."""
        if "\0" in word:  # never in git's text, and SQLite would only look at what is before it
            return "0", []
        if self._can_search_text and len(word) >= 3:
            text = '"' + word.replace('"', '""') + '"'
            return ("c.id IN (SELECT rowid FROM index_text WHERE index_text MATCH ?)",
                    [f"{{{' '.join(columns)}}} : {text}"])  # fmt: skip
        pattern = f"%{like_literal(word)}%"
        tests = {
            "message": "c.body LIKE ? ESCAPE '!'",
            "paths": "EXISTS (SELECT 1 FROM index_files f WHERE f.commit_id = c.id AND (f.path"
            " LIKE ? ESCAPE '!' OR f.old_path LIKE ? ESCAPE '!'))",
            "symbols": "EXISTS (SELECT 1 FROM index_symbols s WHERE s.commit_id = c.id AND s.name"
            " LIKE ? ESCAPE '!')",
        }
        chosen = [tests[c] for c in columns]
        return "(" + " OR ".join(chosen) + ")", [pattern] * sum(t.count("?") for t in chosen)

    def search(self, refs: Sequence[int], query: IndexQuery) -> tuple[list[IndexedCommit], int]:
        """Commits of these branches, newest author date first, and how many there are in all."""
        names = {"message": "message", "files": "paths", "symbols": "symbols"}
        columns = {c: "" for w, c in names.items()
                   if query.where in (None, w) and (w != "symbols" or query.code)}  # fmt: skip
        if not refs or not columns:
            return [], 0
        where = [f"c.id IN (SELECT commit_id FROM index_ref_commits WHERE ref_id IN"  # noqa: S608
                 f" ({_marks(refs)}))"]  # fmt: skip
        params: list[object] = [*refs]
        for word in query.words:
            condition, values = self._word(word, columns)
            if query.where is None and SQLiteStore.is_sha(word):
                condition, values = f"({condition} OR c.sha LIKE ?)", [*values, f"{word.lower()}%"]
            where.append(condition)
            params += values
        for bound, compare in ((query.start, ">="), (query.end, "<")):
            if bound is not None:
                where.append(f"author_date {compare} ?")
                params.append(format_utc(bound))
        # Only fixed text goes into the statement; everything from the user is a parameter.
        rows = self._read(
            "SELECT c.id, sha, subject, author_name, author_email, author_date"  # noqa: S608
            f" FROM index_commits c WHERE {' AND '.join(where)} ORDER BY author_date DESC, sha",
            tuple(params),
        )
        found = [
            r for r in rows
            if query.author is None
            or Person(r["author_name"], r["author_email"]).is_called(query.author)
        ]  # fmt: skip
        chosen = found[query.offset : query.offset + query.limit]
        return [self._found(r, refs, query, columns) for r in chosen], len(found)

    def _found(
        self, row: sqlite3.Row, refs: Sequence[int], query: IndexQuery, columns: Mapping[str, str]
    ) -> IndexedCommit:
        words = [w.casefold() for w in query.words]

        def has(*texts: str | None) -> bool:
            return any(w in t.casefold() for w in words for t in texts if t)

        key = row["id"]
        body = self._read("SELECT body FROM index_commits WHERE id = ?", (key,))[0]["body"]
        files = self._read("SELECT * FROM index_files WHERE commit_id = ? ORDER BY seq", (key,))
        paths = {f["seq"]: f["path"] for f in files}
        symbols = self._read(
            "SELECT * FROM index_symbols WHERE commit_id = ? ORDER BY file_seq, seq", (key,)
        ) if query.code else []  # fmt: skip
        tests = self._read(
            "SELECT path, confidence FROM index_tests WHERE commit_id = ? ORDER BY seq", (key,)
        ) if query.code else []  # fmt: skip
        return IndexedCommit(
            row["sha"], row["subject"], row["author_name"], parse_utc(row["author_date"]),
            tuple(FoundFile(f["path"], f["old_path"], f["status"]) for f in files
                  if "paths" in columns and has(f["path"], f["old_path"])),
            tuple(FoundSymbol(paths[s["file_seq"]], s["name"], s["kind"], s["status"])
                  for s in symbols if "symbols" in columns and has(s["name"])),
            tuple(FoundTest(t["path"], t["confidence"]) for t in tests),
            self._group(refs[0], key) if query.code else None,
            "message" in columns and has(body),
        )  # fmt: skip

    def _group(self, ref_id: int, commit: int) -> FoundGroup | None:
        rows = self._read(
            "SELECT g.id, label FROM index_ref_commits r JOIN index_group_commits m"
            " ON m.ref_id = r.ref_id AND m.position = r.position JOIN index_groups g"
            " ON g.id = m.group_id WHERE r.ref_id = ? AND r.commit_id = ?", (ref_id, commit)
        )  # fmt: skip
        if not rows:
            return None
        members = self._read(
            "SELECT sha FROM index_group_commits m JOIN index_ref_commits r ON r.ref_id = m.ref_id"
            " AND r.position = m.position JOIN index_commits c ON c.id = r.commit_id"
            " WHERE group_id = ? ORDER BY m.position", (rows[0]["id"],)
        )  # fmt: skip
        return FoundGroup(rows[0]["label"], tuple(r["sha"] for r in members))
