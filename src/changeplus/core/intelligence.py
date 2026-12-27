"""Answers for an AI client from the repository index: history, changed code, tests, relations.

Everything comes from what ``changeplus index`` stored. Nothing here makes or refreshes an index;
an old one is used as it is, and every answer says how old. Git is only asked for the branches and
their newest commits, and to turn a branch or tag into a commit.

Without permission to read source code, everything that was read from code is left out, although it
is still stored: symbols, line numbers, tests, connections found in code, and groups made with it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from changeplus.analysis.grouping import BROAD_FILES, enough
from changeplus.analysis.grouping import Reason as Found
from changeplus.analysis.languages import LABELS
from changeplus.collectors.git import GitRepository
from changeplus.collectors.ranges import branches, read_target
from changeplus.config.paths import Paths
from changeplus.config.settings import Settings
from changeplus.core import intelligence_model as model
from changeplus.core.changes import FileAnalysis
from changeplus.core.dates import format_utc
from changeplus.core.indexing import BranchState, branch_state, existing_index, index_state
from changeplus.core.summary import resolve_author
from changeplus.models import ConfigError, FileStatus, IndexNotFoundError
from changeplus.reports.changes import NOT_SEARCHED, TESTS_NOTE
from changeplus.reports.index import condition
from changeplus.reports.snapshot import STATUS_WORDS, plural, repository_name
from changeplus.storage.index import FoundGroup, IndexedCommit, IndexQuery, RepositoryIndex
from changeplus.storage.index_reader import Head, StoredGroup

PAGE_SIZE = 30_000
"""Characters of JSON in the list of one answer. A page ends early instead of growing over it."""

_TEXT, _PATH = 300, 1000  # a longer text or path is cut
_SHAS, _FEW, _MANY = 10, 5, 40
_WITHOUT_CODE = frozenset(
    {"reverts", "fixup", "same_issue", "shared_words", "same_file", "same_merge"}
)
"""Reasons that come from messages, file names and merges alone."""

_HEX = re.compile(r"[0-9a-fA-F]{4,40}")
_REFRESH = "The developer can update it with: changeplus index"
_HIDDEN = (
    "The developer has not allowed reading source code here, so symbols, line numbers, related "
    "tests and everything else that was read from code is left out. They can allow it with: "
    "changeplus init --code"
)


def _cut(text: str, limit: int = _TEXT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _path(text: str) -> str:
    return _cut(text, _PATH)


def _index_of(branch: BranchState) -> model.BranchIndex:
    return model.BranchIndex(
        branch=_cut(branch.name), checked_out=branch.current, up_to_date=branch.fresh,
        state=condition(branch), indexed_to=branch.tip, indexed_commits=branch.indexed,
        total_commits=branch.total, new_commits=branch.behind,
        refreshed_at=format_utc(branch.refreshed_at),
    )  # fmt: skip


def index_status(
    repository: Path, *, paths: Paths, settings: Settings | None = None, git: Path | None = None
) -> model.IndexStatus:
    """Also an answer, not an error, if there is no index."""
    try:
        state = index_state(repository, paths=paths, settings=settings, git=git)
    except IndexNotFoundError as exc:
        return model.IndexStatus(
            repository=repository_name(repository), indexed=False, code_allowed=None, branches=[],
            stored={}, next_step=f"{exc.message}. The developer has to run changeplus index in the "
            "repository. This server never makes or updates an index.",
        )  # fmt: skip
    current = [b for b in state.branches if b.current]
    step = None
    if not current:
        step = "The checked-out branch is not in the index. The developer can add it with: "\
               "changeplus index"
    elif not current[0].fresh:
        step = f"The index of the checked-out branch is {condition(current[0])}. {_REFRESH}"
    totals = dict(state.totals)
    if not state.code_allowed:
        for hidden in ("symbols", "tests", "groups"):
            del totals[hidden]
    shown = sorted(state.branches, key=lambda b: not b.current)
    return model.IndexStatus(
        repository=state.repository, indexed=True, code_allowed=state.code_allowed,
        branches=[_index_of(b) for b in shown[:_MANY]],
        branches_omitted=len(shown[_MANY:]),
        stored=totals, next_step=step,
    )  # fmt: skip


@contextmanager
def open_intelligence(
    repository: Path, branch: str | None = None, *, paths: Paths,
    settings: Settings | None = None, git: Path | None = None,
) -> Iterator[Intelligence]:  # fmt: skip
    """The index of one branch, by default the checked-out one."""
    settings = settings or Settings()
    with existing_index(repository, paths, settings, git) as (repo, index, repo_id):
        target = read_target(repo)
        refs = index.refs(repo_id)
        name = target.ref_name
        if branch is not None:
            name = branch if branch in refs else f"refs/heads/{branch}"
        ref = refs.get(name)
        if ref is None:
            known = ", ".join(_cut(n.removeprefix("refs/heads/")) for n in list(refs)[:_SHAS])
            raise IndexNotFoundError(
                f"the branch {_cut(branch or target.display_name)} is not in the index",
                hint="the developer can check it out and run changeplus index; "
                f"indexed: {known or 'no branch'}",
            )
        state = branch_state(repo, ref, target, branches(repo))
        yield Intelligence(repo, index, ref.id, state, settings)


@dataclass(frozen=True, slots=True)
class _Cut:
    """A page as far as it fits."""

    total: int
    offset: int
    next_offset: int | None


T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)


def _fit(
    items: Sequence[T], offset: int, limit: int, make: Callable[[T], M], total: int | None = None
) -> tuple[list[M], _Cut]:
    """Make the items of a page. ``items`` are all of them, or only the page if ``total``."""
    wanted = items[offset : offset + limit] if total is None else items
    count = len(items) if total is None else total
    page: list[M] = []
    size = 0
    for item in wanted:
        made = make(item)
        size += len(made.model_dump_json())
        if page and size > PAGE_SIZE:
            break
        page.append(made)
    after = offset + len(page)
    return page, _Cut(count, offset, after if page and after < count else None)


class Intelligence:
    def __init__(
        self, repo: GitRepository, index: RepositoryIndex, ref_id: int, state: BranchState,
        settings: Settings,
    ) -> None:  # fmt: skip
        self._repo, self._index, self._ref = repo, index, ref_id
        self._state, self._settings = state, settings
        self._read = index.on_branch(ref_id)
        self._code = repo.code_allowed

    # -- what every answer has ----------------------------------------------------------------

    def _about(self, *notes: str) -> dict[str, object]:
        found = []
        if not self._state.fresh:
            found.append(f"The index is {condition(self._state)}. {_REFRESH}")
        if not self._code:
            found.append(_HIDDEN)
        elif missing := self._read.without_code():
            found.append(
                f"{plural(missing, 'indexed commit')} had no source code read, so symbols, tests "
                f"and connections are missing there. {_REFRESH}"
            )
        return {
            "repository": repository_name(self._repo.layout.root), "index": _index_of(self._state),
            "code_allowed": self._code, "notes": [*found, *(n for n in notes if n)],
        }  # fmt: skip

    def _page(self, cut: _Cut, *notes: str) -> dict[str, object]:
        return {**self._about(*notes), "total": cut.total, "offset": cut.offset,
                "next_offset": cut.next_offset}  # fmt: skip

    def _commit(self, commit: str) -> Head:
        """By the start of its SHA, or by a branch or tag that git knows."""
        found = self._read.find(commit) if _HEX.fullmatch(commit) else []
        if len(found) > 1:
            raise ConfigError(f"several commits start with {commit}", hint="give more of the SHA")
        if not found:
            sha = self._repo.resolve_ref(commit)
            found = self._read.find(sha)
            if not found:
                raise IndexNotFoundError(
                    f"commit {sha[:10]} is in git, but not in the index of {self._state.name}",
                    hint=f"it is newer than the index or on another branch. {_REFRESH}",
                )
        return found[0]

    def _group_of(self, head: Head) -> StoredGroup | None:
        groups, _ = self._read.groups(code=self._code)
        return next((g for g in groups if head.position in g.positions), None)

    def _group_ref(self, group: StoredGroup | None) -> model.GroupRef | None:
        if group is None:
            return None
        shown = group.positions[-_SHAS:]
        heads = self._read.heads(shown)
        return model.GroupRef(in_common=_cut(group.label), commits=[heads[p].sha for p in shown],
                              commit_count=len(group.positions))  # fmt: skip

    def _allowed(self, reasons: Iterable[Found]) -> list[Found]:
        """Those that may be shown, if they are still enough to connect two commits."""
        kept = [r for r in reasons if self._code or r.code in _WITHOUT_CODE]
        return kept if kept and enough(kept) else []

    # -- questions ------------------------------------------------------------------------------

    def overview(self) -> model.Overview:
        read = self._read
        totals = read.totals()
        authors = read.authors()
        gone = read.gone()
        present = [f for f in read.files_by_changes() if f[0] not in gone]
        languages = Counter(LABELS[lang] for _, lang, _ in present if lang)
        symbols = [s for s in (read.most_changed_symbols(500) if self._code else ())
                   if s["path"] not in gone]  # fmt: skip
        groups, hidden = read.groups(code=self._code)
        recent = [self._group_ref(g) for g in groups[:_FEW]]
        return model.Overview.model_validate({
            **self._about(_hidden_groups(hidden)),
            "commits": totals["commits"], "merges": totals["merges"] or 0,
            "first_commit_date": totals["first"], "last_commit_date": totals["last"],
            "authors": [{"name": _cut(name), "count": n} for name, n in authors[:_SHAS]],
            "authors_omitted": len(authors[_SHAS:]),
            "languages": [{"name": n, "count": c} for n, c in languages.most_common()],
            "present_files": len(present),
            "most_changed_files": [{"name": _path(p), "count": n} for p, _, n in present[:_SHAS]],
            "most_changed_symbols": [
                {"name": _cut(s["name"]), "count": s["n"], "path": _path(s["path"]),
                 "kind": s["kind"]}
                for s in symbols[:_SHAS]
            ],
            "symbol_changes": totals["symbols"] if self._code else 0,
            "related_test_files": totals["tests"] if self._code else 0,
            "feature_groups": len(groups),
            "recent_groups": [g for g in recent if g is not None],
            "recent_commits": [_ref(h) for h in read.newest(_FEW)],
        })  # fmt: skip

    def search(
        self, text: str, *, where: str | None = None, author: str | None = None,
        start: datetime | None = None, end: datetime | None = None, offset: int = 0,
        limit: int = 20,
    ) -> model.SearchResults:  # fmt: skip
        """The commits that contain every word. ``end`` is not included."""
        words = tuple(dict.fromkeys(text.split()))
        if not words:
            raise ConfigError("the search text is empty")
        if where == "symbols":
            self._repo.require_code()
        found, total = self._index.search([self._ref], IndexQuery(
            words, self._code, where, resolve_author(author, self._settings), start, end,
            limit, offset,
        ))  # fmt: skip

        def hit(c: IndexedCommit) -> model.SearchHit:
            places = (("message", c.message), ("files", c.files), ("symbols", c.symbols))
            matched = [name for name, there in places if there]
            if where is None and any(_HEX.fullmatch(w) and c.sha.startswith(w.lower())
                                     for w in words if len(w) >= 7):
                matched.append("sha")
            tests = [t.path for t in c.tests if t.confidence == "confirmed"]
            return model.SearchHit.model_validate({
                "sha": c.sha, "subject": _cut(c.subject), "author": _cut(c.author),
                "date": format_utc(c.author_date), "matched_in": matched,
                "files": [_file(f.path, f.old_path, f.status) for f in c.files[:_SHAS]],
                "files_omitted": len(c.files[_SHAS:]),
                "symbols": [
                    {"path": _path(s.path), "name": _cut(s.name), "kind": s.kind,
                     "change": s.status} for s in c.symbols[:_SHAS]
                ],
                "symbols_omitted": len(c.symbols[_SHAS:]),
                "confirmed_tests": [_path(t) for t in tests[:_FEW]],
                "group": _found_group(c.group),
            })  # fmt: skip

        page, cut = _fit(found, offset, limit, hit, total)
        return model.SearchResults.model_validate(
            {**self._page(cut), "text": " ".join(words), "results": page}
        )

    def commit(
        self, commit: str, *, file: str | None = None, offset: int = 0, limit: int = 20
    ) -> model.CommitDetails:
        """One commit with the evidence for each file, or only for ``file``."""
        head = self._commit(commit)
        (stored,) = self._index.load([head.id])
        files = stored.files
        if file is not None:
            name = _given(file)
            files = tuple(f for f in files if name in (f.file.path_display, _old(f)))
            if not files:
                raise ConfigError(f"commit {head.sha[:10]} did not change {_path(name)}")
        page, cut = _fit(files, offset, limit, self._evidence)
        tests = self._read.tests(commit=head.id) if self._code else []
        searched = self._code and self._read.tests_searched(head.id)
        connected = sum(bool(self._allowed(r))
                        for r in self._read.connections(head.position).values())  # fmt: skip
        unread = self._code and not searched and any(f.language for f in stored.files)
        notes = [
            "This is a merge. Its files are compared with its first parent."
            if len(head.parents) > 1 else "",
            NOT_SEARCHED if unread else "",
            "Git could not give everything about this commit: "
            + ", ".join(stored.commit.incomplete) if stored.commit.incomplete else "",
            TESTS_NOTE if tests else "",
        ]  # fmt: skip
        return model.CommitDetails.model_validate({
            **self._page(cut, *notes), "commit": _ref(head), "parents": list(head.parents[:_SHAS]),
            "files": page, "tests_searched": searched,
            "related_tests": [_test(t, _reasons(t), 2) for t in tests[:_FEW]],
            "related_tests_omitted": len(tests[_FEW:]),
            "group": self._group_ref(self._group_of(head)), "connected_commits": connected,
        })  # fmt: skip

    def _evidence(self, item: FileAnalysis) -> model.FileEvidence:
        shown = self._code
        symbols = item.symbols if shown else ()
        places = item.hunks if shown else ()
        limits = list(item.limitations)
        if not shown and item.language:
            limits = ["code_access_required"]
        return model.FileEvidence.model_validate({
            **_file(item.file.path_display, _old(item), item.file.status.value).model_dump(),
            "insertions": item.file.insertions, "deletions": item.file.deletions,
            "language": LABELS[item.language] if item.language else None,
            "evidence": item.level.value if shown else "metadata",
            "symbols": [
                {
                    "name": _cut(s.symbol.name), "kind": s.symbol.kind, "change": s.status.value,
                    "declaration_changed": s.declaration_changed,
                    "lines": [s.new.first_line, s.new.last_line] if s.new else None,
                    "old_lines": [s.old.first_line, s.old.last_line] if s.old else None,
                }
                for s in symbols[:_MANY]
            ],
            "symbols_omitted": len(symbols[_MANY:]),
            "changed_places": [
                [h.old_start, h.old_count, h.new_start, h.new_count] for h in places[:_MANY]
            ],
            "changed_places_omitted": len(places[_MANY:]),
            "places_outside_symbols": len(item.outside) if shown else 0,
            "limitations": limits,
        })  # fmt: skip

    def history(
        self, *, file: str | None = None, symbol: str | None = None, offset: int = 0,
        limit: int = 20,
    ) -> model.CodeHistory:  # fmt: skip
        """The commits that changed a file, or a function, class or method."""
        if file is None and symbol is None:
            raise ConfigError("give a file, a symbol, or both")
        names = self._names(file) if file is not None else ()
        if symbol is not None:
            self._repo.require_code()
            rows = self._read.symbol_changes(symbol, names or None)
            if not rows:
                raise ConfigError(
                    f"no indexed commit changed a symbol called {_cut(symbol)}"
                    + (f" in {_path(names[0])}" if names else ""),
                    hint="names are matched exactly, with upper and lower case; search_history "
                    "finds parts of names",
                )
        else:
            rows = self._read.file_changes(names)
        heads = self._read.heads({r["position"] for r in rows[offset : offset + limit]})

        def record(row: sqlite3.Row) -> model.ChangeRecord:
            symbols = [
                s for s in (self._read.symbols(row["commit_id"], row["seq"]) if self._code else ())
                if symbol is None or _is(s["name"], symbol)
            ]  # fmt: skip
            return model.ChangeRecord.model_validate({
                **_ref(heads[row["position"]]).model_dump(),
                "file": _file(row["path"], row["old_path"], row["status"]),
                "symbols": [
                    {
                        "name": _cut(s["name"]), "kind": s["kind"], "change": s["status"],
                        "declaration_changed": bool(s["declaration_changed"]),
                        "lines": _span(s["new_first"], s["new_last"]),
                        "old_lines": _span(s["old_first"], s["old_last"]),
                    }
                    for s in symbols[:_SHAS]
                ],
                "symbols_omitted": len(symbols[_SHAS:]),
            })  # fmt: skip

        page, cut = _fit(rows, offset, limit, record)
        return model.CodeHistory.model_validate({
            **self._page(cut, "A renamed function appears as removed and added."
                         if symbol is not None else ""),
            "file": _path(names[0]) if names else None,
            "earlier_names": [_path(n) for n in names[1:_SHAS]], "symbol": symbol, "changes": page,
        })  # fmt: skip

    def _names(self, file: str) -> tuple[str, ...]:
        """The file with its earlier names, if the branch ever had it."""
        names = self._read.names(_given(file))
        if len(names) == 1 and not self._read.file_changes(names):
            raise ConfigError(
                f"no indexed commit of {_cut(self._state.name)} changed the file {_path(names[0])}",
                hint="give the path from the top of the repository, such as src/app.py; "
                "search_history finds parts of paths",
            )
        return names

    def tests(
        self, *, commit: str | None = None, file: str | None = None, symbol: str | None = None,
        offset: int = 0, limit: int = 20,
    ) -> model.RelatedTests:  # fmt: skip
        """Tests found when a commit was indexed, or in every commit that changed the code."""
        self._repo.require_code()
        if (commit is None) == (file is None and symbol is None):
            raise ConfigError("give a commit, or a file, a symbol, or both of these")
        unsearched = False
        names: tuple[str, ...] = ()
        if commit is not None:
            head = self._commit(commit)
            unsearched = not self._read.tests_searched(head.id)
            rows = self._read.tests(commit=head.id)
        else:
            names = self._names(file) if file is not None else ()
            rows = self._read.tests(names=names, symbol=symbol)
        found: dict[str, tuple[sqlite3.Row, list[dict[str, object]], list[str]]] = {}
        for row in rows:
            reasons = [
                r for r in _reasons(row)
                if (not names or r["path"] in names)
                and (symbol is None or _is(str(r["symbol"] or ""), symbol))
            ]  # fmt: skip
            if reasons:
                found.setdefault(row["path"], (row, reasons, []))[2].append(row["sha"])
        gone = self._read.gone()
        ordered = sorted(
            found.values(),
            key=lambda t: (t[0]["path"] in gone, t[0]["confidence"] != "confirmed", -len(t[2]),
                           t[0]["path"]),
        )  # fmt: skip

        def item(
            entry: tuple[sqlite3.Row, list[dict[str, object]], list[str]],
        ) -> model.RelatedTestItem:
            row, reasons, commits = entry
            return model.RelatedTestItem(
                **_test(row, reasons, _FEW).model_dump(), commits=commits[:_FEW],
                commit_count=len(commits), deleted_later=row["path"] in gone,
            )  # fmt: skip

        page, cut = _fit(ordered, offset, limit, item)
        notes = [TESTS_NOTE, NOT_SEARCHED if unsearched else ""]
        if commit is None:
            notes.append("Confidence, reasons and line numbers are from the newest commit listed "
                         "for each test, so the lines may have moved since.")  # fmt: skip
        return model.RelatedTests.model_validate({**self._page(cut, *notes), "tests": page})

    def related_commits(
        self, commit: str, *, offset: int = 0, limit: int = 20
    ) -> model.RelatedCommits:
        head = self._commit(commit)
        found = {p: kept for p, reasons in self._read.connections(head.position).items()
                 if (kept := self._allowed(reasons))}  # fmt: skip
        group = self._group_of(head)
        together = group.positions if group else ()
        ordered = sorted(found, key=lambda p: (
            -sum(r.strong for r in found[p]), -len(found[p]), abs(p - head.position), p,
        ))  # fmt: skip
        heads = self._read.heads(ordered[offset : offset + limit])

        def related(position: int) -> model.RelatedCommit:
            return model.RelatedCommit(
                **_ref(heads[position]).model_dump(),
                when="before" if position < head.position else "after",
                same_group=position in together,
                reasons=[_reason(r) for r in found[position][:_SHAS]],
            )

        page, cut = _fit(ordered, offset, limit, related)
        return model.RelatedCommits.model_validate({
            **self._page(cut, "Commits are only compared with those near them in the history, so "
                         "an old connection can be missing."),
            "commit": _ref(head), "related": page,
        })  # fmt: skip

    def related_files(self, file: str, *, offset: int = 0, limit: int = 20) -> model.RelatedFiles:
        """Files that changed in the same commits, and tests that use the file."""
        names = self._names(file)
        rows = self._read.file_changes(names)
        position = {r["commit_id"]: r["position"] for r in rows}
        paths = self._read.paths(position, BROAD_FILES)
        together: dict[str, list[int]] = {}
        for commit in sorted(paths, key=lambda c: -position[c]):
            for path in dict.fromkeys(paths[commit]):
                if path not in names:
                    together.setdefault(path, []).append(position[commit])
        tests: dict[str, str] = {}
        for row in self._read.tests(names=names) if self._code else ():
            if row["path"] not in names and any(r["path"] in names for r in _reasons(row)):
                tests.setdefault(row["path"], row["confidence"])
        gone = self._read.gone()
        ordered = sorted(
            together.keys() | tests.keys(),
            key=lambda p: (p in gone, -len(together.get(p, ())), p not in tests, p),
        )
        shown = {p for path in ordered[offset : offset + limit]
                 for p in together.get(path, [])[:_FEW]}  # fmt: skip
        heads = self._read.heads(shown)

        def related(path: str) -> model.RelatedFile:
            both = together.get(path, [])
            return model.RelatedFile.model_validate({
                "path": _path(path), "changed_together": len(both),
                "commits": [heads[p].sha for p in both[:_FEW]],
                "related_test": tests.get(path), "deleted_later": path in gone,
            })  # fmt: skip

        page, cut = _fit(ordered, offset, limit, related)
        left_out = len(position) - len(paths)
        return model.RelatedFiles.model_validate({
            **self._page(
                cut, "Files that change together are often, but not always, connected.",
                f"{plural(left_out, 'commit')} with more than {BROAD_FILES} files left out."
                if left_out else "",
            ),
            "file": _path(names[0]), "earlier_names": [_path(n) for n in names[1:_SHAS]],
            "commits_with_file": len(position), "related": page,
        })  # fmt: skip

    def groups(
        self, *, text: str | None = None, commit: str | None = None, file: str | None = None,
        offset: int = 0, limit: int = 10,
    ) -> model.FeatureGroups:  # fmt: skip
        """Groups of connected commits. The filters all have to fit."""
        groups, hidden = self._read.groups(code=self._code)
        if commit is not None:
            position = self._commit(commit).position
            groups = [g for g in groups if position in g.positions]
        if file is not None:
            touched = {r["position"] for r in self._read.file_changes(self._names(file))}
            groups = [g for g in groups if touched & set(g.positions)]
        if text is not None:
            words = text.casefold().split()
            if not words:
                raise ConfigError("the search text is empty")
            heads = self._read.heads({p for g in groups for p in g.positions})
            groups = [
                g for g in groups
                if all(w in " ".join([g.label, *(heads[p].subject for p in g.positions)]).casefold()
                       for w in words)
            ]  # fmt: skip
        page, cut = _fit(groups, offset, limit, self._group)
        return model.FeatureGroups.model_validate({
            **self._page(cut, "Groups are commits that belong together by the evidence shown. They "
                         "are not a list of the project's features.", _hidden_groups(hidden)),
            "groups": page,
        })  # fmt: skip

    def _group(self, group: StoredGroup) -> model.FeatureGroup:
        heads = self._read.heads(group.positions)
        shown = group.positions[-_SHAS:]
        paths = self._read.paths([heads[p].id for p in group.positions], BROAD_FILES)
        files = Counter(path for changed in paths.values() for path in set(changed))
        ordered = sorted(files, key=lambda p: (-files[p], p))
        links: dict[tuple[int, int], list[Found]] = {}
        for first, second, reason in self._read.inside(group.positions[-200:]):
            links.setdefault((first, second), []).append(reason)
        evidence = [(pair, r) for pair, reasons in links.items() for r in self._allowed(reasons)]
        return model.FeatureGroup(
            in_common=_cut(group.label), commits=[_ref(heads[p]) for p in shown],
            commit_count=len(group.positions), files=[_path(p) for p in ordered[:_SHAS]],
            files_omitted=len(ordered[_SHAS:]),
            evidence=[
                model.Connection(commits=[heads[a].sha, heads[b].sha], reason=_reason(r))
                for (a, b), r in evidence[:_SHAS]
            ],
            evidence_omitted=len(evidence[_SHAS:]),
        )  # fmt: skip


# -- small parts -------------------------------------------------------------------------------


def _hidden_groups(count: int) -> str:
    if not count:
        return ""
    return f"{plural(count, 'group')} left out, because source code was read to make them."


def _given(file: str) -> str:
    """A path as git writes it. It is only compared with stored names."""
    return file.strip().removeprefix("./")


def _is(name: str, symbol: str) -> bool:
    return name == symbol or name.endswith(f".{symbol}")


def _old(item: FileAnalysis) -> str | None:
    old = item.file.old_path_bytes
    return None if old is None else old.decode("utf-8", "backslashreplace")


def _span(first: int | None, last: int | None) -> list[int] | None:
    return None if first is None or last is None else [first, last]


def _ref(head: Head) -> model.CommitRef:
    return model.CommitRef(sha=head.sha, subject=_cut(head.subject), author=_cut(head.author),
                           date=format_utc(head.date))  # fmt: skip


def _file(path: str, old_path: str | None, status: str) -> model.FileRef:
    return model.FileRef(path=_path(path), old_path=_path(old_path) if old_path else None,
                         change=STATUS_WORDS[FileStatus(status)])  # fmt: skip


def _reason(reason: Found) -> model.Reason:
    return model.Reason(code=reason.code, strong=reason.strong, text=_cut(reason.text))


def _reasons(row: sqlite3.Row) -> list[dict[str, object]]:
    found: list[dict[str, object]] = json.loads(row["reasons"])
    return found


def _test(row: sqlite3.Row, reasons: Sequence[dict[str, object]], count: int) -> model.TestRef:
    return model.TestRef.model_validate({
        "path": _path(row["path"]), "confidence": row["confidence"],
        "changed_in_same_commit": bool(row["changed_too"]),
        "reasons": [
            {
                "text": _cut(str(r["text"])), "file": _path(str(r["path"])), "symbol": r["symbol"],
                "test_functions": list(r["tests"])[:_SHAS],  # type: ignore[call-overload]
                "test_lines": list(r["lines"])[:_SHAS],  # type: ignore[call-overload]
                "import_line": r["import_line"],
            }
            for r in reasons[:count]
        ],
    })  # fmt: skip


def _found_group(group: FoundGroup | None) -> model.GroupRef | None:
    if group is None:
        return None
    return model.GroupRef(in_common=_cut(group.label), commits=list(group.commits[-_SHAS:]),
                          commit_count=len(group.commits))  # fmt: skip
