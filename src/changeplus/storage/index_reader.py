"""Questions about one branch of the repository index. Nothing here writes.

A path is compared with the stored names as text and never opened. Merges repeat what the commits
they brought in changed, so questions about files leave them out.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from changeplus.analysis.grouping import Reason
from changeplus.core.dates import parse_utc

_MANY = 500  # values in one statement
_RENAMES = 50  # earlier names of one file that are followed

Read = Callable[[str, tuple[Any, ...]], list[sqlite3.Row]]

_COMMITS = "index_ref_commits r JOIN index_commits c ON c.id = r.commit_id"
_NO_MERGE = "json_array_length(c.parents) < 2"
_FROM_CODE = (
    "(c.code_state = 'read' AND EXISTS (SELECT 1 FROM index_files x WHERE x.commit_id = c.id"
    " AND x.language IS NOT NULL))"
)
"""The source code of this commit was read, so what was concluded from it may show code."""


@dataclass(frozen=True, slots=True)
class Head:
    """One commit of the branch. ``position`` counts from 0, the oldest."""

    id: int
    position: int
    sha: str
    subject: str
    author: str
    date: datetime
    parents: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StoredGroup:
    id: int
    label: str
    positions: tuple[int, ...]


def _marks(values: Collection[object]) -> str:
    return ",".join("?" * len(values))


def _parts(values: Iterable[Any]) -> Iterable[list[Any]]:
    listed = list(values)
    return (listed[i : i + _MANY] for i in range(0, len(listed), _MANY))


class BranchReader:
    """Only fixed text goes into the statements; everything from outside is a parameter."""

    def __init__(self, read: Read, ref_id: int) -> None:
        self._ask = read
        self._ref = ref_id

    # -- commits ----------------------------------------------------------------------------

    def find(self, start_of_sha: str) -> list[Head]:
        """The commits whose SHA starts like this, at most two."""
        return self._heads("c.sha LIKE ?", (f"{start_of_sha.lower()}%",), "LIMIT 2")

    def heads(self, positions: Iterable[int]) -> dict[int, Head]:
        return {
            h.position: h for part in _parts(positions)
            for h in self._heads(f"r.position IN ({_marks(part)})", tuple(part))
        }  # fmt: skip

    def newest(self, count: int) -> list[Head]:
        return self._heads("1", (), f"ORDER BY r.position DESC LIMIT {int(count)}")

    def _heads(self, where: str, params: tuple[Any, ...], end: str = "") -> list[Head]:
        rows = self._ask(
            "SELECT c.id, position, sha, subject, author_name, author_date, parents"  # noqa: S608
            f" FROM {_COMMITS} WHERE r.ref_id = ? AND {where} {end}", (self._ref, *params)
        )  # fmt: skip
        return [Head(r["id"], r["position"], r["sha"], r["subject"], r["author_name"],
                     parse_utc(r["author_date"]), tuple(json.loads(r["parents"])))
                for r in rows]  # fmt: skip

    def without_code(self) -> int:
        return int(self._ask(f"SELECT count(*) FROM {_COMMITS} WHERE r.ref_id = ?"  # noqa: S608
                             " AND c.code_state <> 'read'", (self._ref,))[0][0])  # fmt: skip

    # -- files --------------------------------------------------------------------------------

    def names(self, path: str) -> tuple[str, ...]:
        """This path and the names the file had before, as far as git recognized the renames."""
        found, new = [path], [path]
        while new and len(found) < _RENAMES:
            rows = self._ask(
                f"SELECT DISTINCT old_path FROM {_COMMITS} JOIN index_files f"  # noqa: S608
                " ON f.commit_id = c.id WHERE r.ref_id = ? AND f.status = 'R'"
                f" AND f.path IN ({_marks(new)}) ORDER BY old_path", (self._ref, *new),
            )  # fmt: skip
            new = [r["old_path"] for r in rows if r["old_path"] not in found]
            found += new
        return tuple(found[:_RENAMES])

    def file_changes(self, names: Sequence[str]) -> list[sqlite3.Row]:
        """Every change of a file with one of these names, the newest first."""
        marks = _marks(names)
        return self._ask(
            f"SELECT r.position, f.* FROM {_COMMITS} JOIN index_files f"  # noqa: S608
            f" ON f.commit_id = c.id WHERE r.ref_id = ? AND {_NO_MERGE}"
            f" AND (f.path IN ({marks}) OR (f.status = 'R' AND f.old_path IN ({marks})))"
            " ORDER BY r.position DESC, f.seq", (self._ref, *names, *names),
        )  # fmt: skip

    def symbol_changes(self, symbol: str, names: Sequence[str] | None) -> list[sqlite3.Row]:
        """Every change of a file in which ``symbol`` changed, the newest first. ``refresh`` also
        finds ``Session.refresh``."""
        where = f" AND f.path IN ({_marks(names)})" if names is not None else ""
        return self._ask(
            f"SELECT DISTINCT r.position, f.* FROM {_COMMITS} JOIN index_symbols s"  # noqa: S608
            " ON s.commit_id = c.id JOIN index_files f ON f.commit_id = c.id AND f.seq = s.file_seq"
            f" WHERE r.ref_id = ? AND {_NO_MERGE} AND (s.name = ? OR"
            f" substr(s.name, -length(?)) = ?){where} ORDER BY r.position DESC, f.seq",
            (self._ref, symbol, f".{symbol}", f".{symbol}", *(names or ())),
        )

    def symbols(self, commit: int, file_seq: int) -> list[sqlite3.Row]:
        return self._ask("SELECT * FROM index_symbols WHERE commit_id = ? AND file_seq = ?"
                         " ORDER BY seq", (commit, file_seq))  # fmt: skip

    def paths(self, commits: Iterable[int], at_most: int) -> dict[int, list[str]]:
        """The paths each commit changed. Commits with more files than ``at_most`` are left out."""
        found: dict[int, list[str]] = defaultdict(list)
        for part in _parts(commits):
            for r in self._ask(
                "SELECT commit_id, path FROM index_files"  # noqa: S608
                f" WHERE commit_id IN ({_marks(part)}) ORDER BY commit_id, seq", tuple(part)
            ):  # fmt: skip
                found[r["commit_id"]].append(r["path"])
        return {commit: paths for commit, paths in found.items() if len(paths) <= at_most}

    def gone(self) -> set[str]:
        """The paths that some commit changed and that the newest indexed commit does not have.

        Only first parents are followed: there a merge lists all that it brought in, so the last
        change of a path is what counts, also after branches that crossed.
        """
        line: set[int] = set()
        wanted: str | None = None
        for r in self._ask(
            f"SELECT c.id, position, sha, parents FROM {_COMMITS} WHERE r.ref_id = ?"  # noqa: S608
            " ORDER BY position DESC", (self._ref,),
        ):  # fmt: skip
            if wanted is None or r["sha"] == wanted:
                line.add(r["id"])
                parents = json.loads(r["parents"])
                wanted = parents[0] if parents else ""
        seen: set[str] = set()
        present: set[str] = set()
        for r in self._ask(
            f"SELECT c.id, f.path, f.old_path, f.status FROM {_COMMITS} JOIN index_files f"  # noqa: S608
            " ON f.commit_id = c.id WHERE r.ref_id = ? ORDER BY position, f.status <> 'R'",
            (self._ref,),
        ):  # fmt: skip
            seen.add(r["path"])
            if r["status"] == "R":
                seen.add(r["old_path"])
            if r["id"] in line:
                if r["status"] == "R":
                    present.discard(r["old_path"])
                (present.discard if r["status"] == "D" else present.add)(r["path"])
        return seen - present

    # -- tests --------------------------------------------------------------------------------

    def tests(self, *, commit: int | None = None, names: Sequence[str] = (),
              symbol: str | None = None) -> list[sqlite3.Row]:  # fmt: skip
        """The stored tests of one commit, or of the commits that changed a file or a symbol."""
        where, params = "", ()  # type: str, tuple[Any, ...]
        if commit is not None:
            where, params = "c.id = ?", (commit,)
        else:
            parts = [_NO_MERGE]
            if names:
                parts.append("c.id IN (SELECT commit_id FROM index_files WHERE path IN"  # noqa: S608
                             f" ({_marks(names)}) OR old_path IN ({_marks(names)}))")  # fmt: skip
                params += (*names, *names)
            if symbol is not None:
                parts.append("c.id IN (SELECT commit_id FROM index_symbols WHERE name = ? OR"
                             " substr(name, -length(?)) = ?)")  # fmt: skip
                params += (symbol, f".{symbol}", f".{symbol}")
            where = " AND ".join(parts)
        return self._ask(
            f"SELECT r.position, c.sha, t.* FROM {_COMMITS} JOIN index_tests t"  # noqa: S608
            f" ON t.commit_id = c.id WHERE r.ref_id = ? AND {where} ORDER BY r.position DESC,"
            " t.seq", (self._ref, *params),
        )  # fmt: skip

    def tests_searched(self, commit: int) -> bool:
        return bool(self._ask("SELECT tests_searched FROM index_commits WHERE id = ?",
                              (commit,))[0][0])  # fmt: skip

    # -- connections and groups ---------------------------------------------------------------

    def connections(self, position: int) -> dict[int, list[Reason]]:
        """The commits that have enough reasons to belong to this one, with the reasons."""
        found: dict[int, list[Reason]] = defaultdict(list)
        for r in self._ask(
            "SELECT * FROM index_reasons WHERE ref_id = ? AND (second = ? OR first = ?) AND linked"
            " ORDER BY second, first, seq", (self._ref, position, position),
        ):  # fmt: skip
            other = r["first"] if r["second"] == position else r["second"]
            found[other].append(_reason(r))
        return found

    def inside(self, positions: Sequence[int]) -> list[tuple[int, int, Reason]]:
        """The reasons between these commits, strong ones first."""
        marks = _marks(positions)
        return [
            (r["first"], r["second"], _reason(r)) for r in self._ask(
                "SELECT * FROM index_reasons WHERE ref_id = ? AND linked"  # noqa: S608
                f" AND second IN ({marks}) AND first IN ({marks})"
                " ORDER BY strong DESC, second, first, seq", (self._ref, *positions, *positions))
        ]  # fmt: skip

    def from_code(self, positions: Collection[int]) -> list[tuple[int, int, Reason]]:
        """The reasons between these commits that were found by reading code, also those that are
        not enough alone."""
        inside = set(positions)
        return [
            (r["first"], r["second"], _reason(r)) for part in _parts(sorted(inside))
            for r in self._ask(
                "SELECT * FROM index_reasons WHERE ref_id = ? AND (code LIKE 'uses%'"  # noqa: S608
                f" OR code LIKE 'tests%') AND second IN ({_marks(part)})"
                " ORDER BY second, first, seq", (self._ref, *part))
            if r["first"] in inside
        ]  # fmt: skip

    def groups(self, *, code: bool) -> tuple[list[StoredGroup], int]:
        """The groups, that with the newest commit first, and how many are left out.

        Without ``code``, a group is left out if the source code of a member was read for it.
        """
        found: dict[int, tuple[str, list[int]]] = {}
        hidden: set[int] = set()
        for r in self._ask(
            f"SELECT g.id, g.label, m.position, {_FROM_CODE} AS from_code"  # noqa: S608
            " FROM index_groups g JOIN index_group_commits m ON m.group_id = g.id"
            " JOIN index_ref_commits r ON r.ref_id = g.ref_id AND r.position = m.position"
            " JOIN index_commits c ON c.id = r.commit_id WHERE g.ref_id = ?"
            " ORDER BY g.id, m.position", (self._ref,),
        ):  # fmt: skip
            found.setdefault(r["id"], (r["label"], []))[1].append(r["position"])
            if r["from_code"] and not code:
                hidden.add(r["id"])
        shown = [StoredGroup(key, label, tuple(positions))
                 for key, (label, positions) in found.items() if key not in hidden]  # fmt: skip
        return sorted(shown, key=lambda g: (-g.positions[-1], g.id)), len(hidden)

    # -- overview -----------------------------------------------------------------------------

    def totals(self) -> sqlite3.Row:
        return self._ask(
            "SELECT count(*) AS commits, min(author_date) AS first, max(author_date) AS last,"  # noqa: S608
            " sum(json_array_length(parents) > 1) AS merges,"
            " (SELECT count(*) FROM index_ref_commits r JOIN index_symbols s"
            " ON s.commit_id = r.commit_id WHERE r.ref_id = ?1) AS symbols,"
            " (SELECT count(DISTINCT t.path) FROM index_ref_commits r JOIN index_tests t"
            " ON t.commit_id = r.commit_id WHERE r.ref_id = ?1) AS tests"
            f" FROM {_COMMITS} WHERE r.ref_id = ?1", (self._ref,)
        )[0]  # fmt: skip

    def authors(self) -> list[tuple[str, int]]:
        return [(r["author_name"], r["n"]) for r in self._ask(
            f"SELECT author_name, count(*) AS n FROM {_COMMITS} WHERE r.ref_id = ?"  # noqa: S608
            " GROUP BY author_name ORDER BY n DESC, author_name", (self._ref,)
        )]  # fmt: skip

    def files_by_changes(self) -> list[tuple[str, str | None, int]]:
        """Every path with its language and the number of commits that changed it."""
        return [(r["path"], r["language"], r["n"]) for r in self._ask(
            "SELECT path, max(language) AS language, count(*) AS n"  # noqa: S608
            f" FROM {_COMMITS} JOIN index_files f ON f.commit_id = c.id WHERE r.ref_id = ?"
            f" AND {_NO_MERGE} GROUP BY path ORDER BY n DESC, path", (self._ref,)
        )]  # fmt: skip

    def most_changed_symbols(self, count: int) -> list[sqlite3.Row]:
        return self._ask(
            f"SELECT f.path, s.name, s.kind, count(*) AS n FROM {_COMMITS}"  # noqa: S608
            " JOIN index_symbols s ON s.commit_id = c.id JOIN index_files f"
            " ON f.commit_id = c.id AND f.seq = s.file_seq WHERE r.ref_id = ?"
            f" AND {_NO_MERGE} GROUP BY f.path, s.name, s.kind ORDER BY n DESC, f.path, s.name"
            " LIMIT ?", (self._ref, count),
        )  # fmt: skip


def _reason(row: sqlite3.Row) -> Reason:
    return Reason(row["code"], row["kind"], bool(row["strong"]), row["text"],
                  json.loads(row["details"]))  # fmt: skip
