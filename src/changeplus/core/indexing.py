"""The repository index: what every commit of a branch changed, kept so that it can be searched.

An index is always the first commits of a branch, in the order of ``analysis/graph.py``. New
commits are added at the end, in steps of ``STEP``, each in one transaction. An interrupted index is
therefore a shorter one, and the next refresh continues it. If the history changed, the common start
is kept.
The result does not depend on the way there: refreshing often gives the same as a rebuild.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from changeplus.analysis.graph import branch_order, merged
from changeplus.analysis.grouping import (
    MERGED_TOGETHER,
    Link,
    Reason,
    connect,
    group,
    label,
)
from changeplus.analysis.parsing import parser_installed
from changeplus.collectors.git import GitRepository, open_repository
from changeplus.collectors.ranges import (
    Target,
    branches,
    count_between,
    parents_of_all,
    read_target,
)
from changeplus.config.paths import Paths, repo_key
from changeplus.config.settings import Settings, StorageMode
from changeplus.core.changes import CommitAnalysis, analyze_commits
from changeplus.core.daily import utc_now
from changeplus.core.dates import resolve_report_zone, start_of_day, system_zone_name
from changeplus.core.related import CodeMap, facts_of, relate
from changeplus.core.summary import resolve_author
from changeplus.models import (
    ChangePlusError,
    Commit,
    ConfigError,
    HistoryUnavailableError,
    IncompleteReason,
    IndexNotFoundError,
    UnknownRefError,
)
from changeplus.reports.persist import repository_lock
from changeplus.reports.snapshot import repository_name
from changeplus.security.paths import shallow_boundaries
from changeplus.storage.db import SQLiteStore
from changeplus.storage.index import (
    IndexedCommit,
    IndexedRef,
    IndexQuery,
    Known,
    Pair,
    RepositoryIndex,
)

FORMAT = 2
"""Raise this when the same commit would be analyzed or grouped differently. Every index is then
made again at its next refresh."""

STEP = 100
CONTEXT = 100
"""A commit can be connected to the others of its step and to this many before the step. What counts
as rare is judged in the same window, so its size is close to what ``activity`` was tested with."""

_FROM_CODE = ("uses_added", "uses_changed", "tests_added", "tests_changed")
_HEAD = "refs/heads/"
_MAKE_ONE = "run changeplus index in the repository first"

Progress = Callable[[str, int, int], None]
"""Called after every step with the branch, the commits done, and all of them."""


@dataclass(frozen=True, slots=True)
class BranchState:
    name: str
    indexed: int
    total: int
    tip: str
    refreshed_at: datetime
    current: bool
    behind: int | None = 0  # new commits in git; None if the history was changed
    gone: bool = False  # the branch is not in git any more

    @property
    def fresh(self) -> bool:
        return not self.gone and self.behind == 0 and self.indexed == self.total


@dataclass(frozen=True, slots=True)
class IndexState:
    repository: str
    branches: tuple[BranchState, ...]
    totals: Mapping[str, int]
    code_allowed: bool
    parsers: bool


@dataclass(frozen=True, slots=True)
class IndexChange:
    """What one refresh did. ``read`` commits were read from git, ``removed`` ones were deleted."""

    state: IndexState
    read: int
    removed: int
    rebuilt: bool


@dataclass(frozen=True, slots=True)
class IndexSearch:
    repository: str
    text: str
    branches: tuple[BranchState, ...]
    commits: tuple[IndexedCommit, ...]
    code_allowed: bool
    without_code: int


def _text(path: Path) -> str:
    """Text that SQLite can hold, even if the path is not valid UTF-8."""
    return os.fsencode(path).decode("utf-8", "backslashreplace")


def _short(name: str) -> str:
    return name.removeprefix(_HEAD)


@contextmanager
def _index(
    repo: GitRepository, paths: Paths, settings: Settings, *, create: bool = False,
    read_only: bool = False,
) -> Iterator[RepositoryIndex | None]:  # fmt: skip
    """``None`` if there is none. With ``read_only`` the database is not created or changed."""
    if settings.storage is StorageMode.NONE:
        raise HistoryUnavailableError(
            "the index needs local storage, which is turned off",
            hint='set storage = "sqlite" in config.toml',
        )
    if not create and not os.path.lexists(paths.database_file):
        yield None
        return
    store = SQLiteStore.open(
        paths.database_file, may_tighten_dir=paths.default_location, read_only=read_only
    )
    try:
        # A database of an earlier version has reports, but no index yet.
        has_index = store.read("SELECT 1 FROM sqlite_master WHERE name = 'index_repositories'")
        yield RepositoryIndex(store) if has_index else None
    finally:
        store.close()


# -- refresh --------------------------------------------------------------------------------


def refresh_index(
    repository: Path, *, every_branch: bool = False, rebuild: bool = False, paths: Paths,
    settings: Settings | None = None, git: Path | None = None,
    clock: Callable[[], datetime] = utc_now, progress: Progress | None = None,
) -> IndexChange:  # fmt: skip
    """Bring the index of the checked-out branch, or of every local branch, up to date.

    With ``rebuild`` it is deleted and made again, with all branches it had.
    """
    repo = open_repository(repository, paths=paths, git=git)
    repo.require_history()
    with (
        repository_lock(paths, f"index-{repo_key(_text(repo.layout.common_dir))}"),
        _index(repo, paths, settings or Settings(), create=True) as index,
    ):
        assert index is not None  # noqa: S101 - it was created
        return _Refresh(repo, index, clock, progress or (lambda *_: None)).run(
            every_branch=every_branch, rebuild=rebuild
        )


@dataclass(slots=True)
class _Branch:
    """The branch being indexed. ``links`` holds every connected pair stored so far."""

    id: int
    name: str
    order: list[str]
    position: dict[str, int]
    parents: Mapping[str, Sequence[str]]
    links: dict[Pair, tuple[bool, ...]] = field(default_factory=dict)


class _Refresh:
    def __init__(
        self, repo: GitRepository, index: RepositoryIndex, clock: Callable[[], datetime],
        progress: Progress,
    ) -> None:  # fmt: skip
        self.repo, self.index, self.clock, self.progress = repo, index, clock, progress
        self.root = _text(repo.layout.root)
        self.can_read = repo.code_allowed and parser_installed()
        self.boundaries = (
            shallow_boundaries(repo.layout) if repo.layout.shallow else frozenset[str]()
        )
        self.known: dict[str, Known] = {}
        self.read = 0
        self.code = CodeMap(repo)

    def run(self, *, every_branch: bool, rebuild: bool) -> IndexChange:
        target, tips, index = read_target(self.repo), branches(self.repo), self.index
        index.prepare_text_search()
        common = _text(self.repo.layout.common_dir)
        found = index.repository(common)
        had = set(index.refs(found[0])) if found else set()
        rebuild = found is not None and (rebuild or found[1] != FORMAT)
        with index.transaction():
            if found is None or rebuild:
                self.repo_id = index.set_repository(common, FORMAT, self.clock())
                index.clear(self.repo_id)
            else:
                self.repo_id = found[0]
            for root in index.worktrees(self.repo_id):
                if not os.path.lexists(root):
                    index.delete_worktree(root)
            keep = {*tips, target.ref_name,
                    *index.refs_in_use(self.repo_id, except_root=self.root)}  # fmt: skip
            for name, old in index.refs(self.repo_id).items():
                if name not in keep:
                    index.delete_ref(old.id)
        self.known = index.known(self.repo_id)
        if target.tip is not None:
            tips[target.ref_name] = target.tip
        wanted = [target.ref_name, *(sorted(tips) if every_branch else ())]
        if rebuild:
            wanted += sorted(had & keep)
        wanted += [n for n, r in index.refs(self.repo_id).items() if not r.complete]
        done: set[str] = set()
        while wanted:
            name = wanted.pop(0)
            tip = tips.get(name) or self._detached(name)
            if tip is not None and name not in done:
                done.add(name)
                wanted += self._branch(name, tip)
        with index.transaction():
            ref = index.refs(self.repo_id).get(target.ref_name)
            index.set_worktree(self.root, self.repo_id, ref.id if ref else None)
            removed = index.remove_unused(self.repo_id)
        state = _state(self.repo, index, self.repo_id, target, tips)
        return IndexChange(state, self.read, removed, rebuild)

    def _detached(self, name: str) -> str | None:
        """The commit of another worktree without a branch, if it still exists."""
        if not name.startswith("HEAD@"):
            return None
        try:
            return self.repo.resolve_ref(name.removeprefix("HEAD@"))
        except UnknownRefError:
            return None

    def _outdated(self, sha: str) -> bool:
        """Whether more can be known about a stored commit now than when it was read."""
        known = self.known[sha]
        return (known.code_state != "read" and self.can_read) or (
            IncompleteReason.SHALLOW_BOUNDARY in known.incomplete and sha not in self.boundaries
        )

    def _branch(self, name: str, tip: str) -> list[str]:
        """Index one branch. Returns other branches that have to be done again because of it."""
        index, refs = self.index, self.index.refs(self.repo_id)
        own = refs.get(name)
        parents = parents_of_all(self.repo, tip)
        order = branch_order(parents, tip)
        total = len(order)
        outdated = {sha for sha in order if sha in self.known and self._outdated(sha)}

        # Continue from the branch with the longest common start, by preference from this one.
        source: IndexedRef | None = own
        start = 0
        for other in sorted(refs.values(), key=lambda r: r.name != name):
            same = _common_start(index.order(other.id), order)
            if same > start:
                source, start = other, same
        if outdated:
            start = min(start, next(i for i, sha in enumerate(order) if sha in outdated))
        if own is not None and source is own and start == total == own.stored:
            with index.transaction():
                index.set_ref(self.repo_id, name, tip, total, self.clock())
            return []

        first = start // STEP * STEP
        links = index.links(source.id) if source is not None else {}
        code = index.reasons(source.id, first, start, _FROM_CODE) if source is not None else []
        changed = {p for pair in links if pair[1] >= first for p in pair}
        again: list[str] = []
        with index.transaction():
            ref_id = index.set_ref(self.repo_id, name, tip, total, self.clock())
            if source is not None and source.id != ref_id:
                index.cut_all(ref_id)
                index.copy_start(source.id, ref_id, commits=start, reasons=first)
                changed = {p for pair in links for p in pair}  # its groups are not there yet
            else:
                index.cut(ref_id, commits=start, reasons=first)
            old = [self.known.pop(sha).id for sha in outdated]
            shared = index.refs_with(old)
            for other in refs.values():
                if other.id != ref_id and other.id in shared:
                    index.cut_all(other.id)
                    again.append(other.name)
            index.delete_commits(old)
            branch = _Branch(ref_id, name, order, {s: i for i, s in enumerate(order)}, parents,
                             {p: v for p, v in links.items() if p[1] < first})  # fmt: skip
            if first == total:
                self._regroup(branch, changed)
        for begin in range(first, total, STEP):
            # The first step also takes back what the old end of the branch had connected.
            self._step(branch, begin, max(start, begin), code, changed)
            code, changed = [], set()
            self.progress(_short(name), min(begin + STEP, total), total)
        return again

    def _step(
        self, branch: _Branch, begin: int, start: int, code: Sequence[tuple[int, int, Reason]],
        changed: Iterable[int],
    ) -> None:
        """Store the commits from ``start`` to the end of the step that starts at ``begin``."""
        index, context = self.index, max(0, begin - CONTEXT)
        shas = branch.order[context : begin + STEP]
        new = [sha for sha in shas[start - context :] if sha not in self.known]
        fresh = {c.commit.sha: c for c in analyze_commits(self.repo, new)[0]} if new else {}
        stored = [sha for sha in shas if sha not in fresh]
        loaded = dict(zip(stored, index.load([self.known[s].id for s in stored]), strict=True))
        items = [fresh.get(sha) or loaded[sha] for sha in shas]
        found = relate(
            self.repo, items, since=start - context, code=self.code,
            brought=lambda c: self._brought(branch, c),
        )  # fmt: skip
        self.code.forget()
        from_code = [*((a - context, b - context, r) for a, b, r in code if a >= context),
                     *found.reasons]  # fmt: skip
        reasons: dict[Pair, tuple[bool, Sequence[Reason]]] = {
            (link.first + context, link.second + context): (True, link.reasons)
            for link in connect(found.facts, from_code)
            if link.second + context >= begin
        }
        weak: dict[Pair, list[Reason]] = defaultdict(list)
        for a, b, reason in from_code:  # kept, because more commits in this step can add to them
            if (a + context, b + context) not in reasons:
                weak[(a + context, b + context)].append(reason)
        links = {pair: tuple(r.strong for r in rs) for pair, (_, rs) in reasons.items()}
        with index.transaction():
            for sha, item in fresh.items():
                tests = found.tests[branch.position[sha] - context]
                state = self._code_state(item)
                key = index.add_commit(self.repo_id, item, tests, state)
                self.known[sha] = Known(key, state, tuple(item.commit.incomplete))
            index.index_text_of([self.known[sha].id for sha in fresh])
            index.add_positions(
                branch.id, start, [self.known[s].id for s in shas[start - context :]]
            )
            index.add_reasons(branch.id, reasons | {p: (False, rs) for p, rs in weak.items()})
            branch.links |= links
            self._regroup(branch, {*changed, *(p for pair in links for p in pair)})
        self.read += len(fresh)

    def _code_state(self, item: CommitAnalysis) -> str:
        if self.can_read or not any(f.language for f in item.files):
            return "read"
        return "no_parser" if self.repo.code_allowed else "not_allowed"

    def _brought(self, branch: _Branch, commit: Commit) -> tuple[str, ...]:
        if self.repo.layout.shallow or not commit.is_merge:
            return ()
        return merged(branch.parents, branch.position, commit.sha, MERGED_TOGETHER)

    def _regroup(self, branch: _Branch, changed: Iterable[int]) -> None:
        """Make the groups again of everything that is connected with ``changed``."""
        near: dict[int, set[int]] = defaultdict(set)
        for a, b in branch.links:
            near[a].add(b)
            near[b].add(a)
        waiting = set(changed)
        self.index.delete_groups(branch.id, waiting)
        while waiting:
            part, edge = set[int](), [waiting.pop()]
            while edge:
                position = edge.pop()
                if position not in part:
                    part.add(position)
                    edge += near[position]
            waiting -= part
            if len(part) == 1:
                continue
            self.index.delete_groups(branch.id, part)
            places = sorted(part)
            number = {p: i for i, p in enumerate(places)}
            links = [
                Link(number[a], number[b],
                     tuple(Reason("", "", strong, "") for strong in branch.links[(a, b)]))
                for a, b in sorted((a, b) for a in places for b in near[a] if a < b)
            ]  # fmt: skip
            for made in group(len(places), links):
                members = [places[i] for i in made.members]
                items = self.index.load(self.index.commits_at(branch.id, members))
                facts, _ = facts_of(items, lambda _: ())
                title = label(facts, type(made)(tuple(range(len(facts))), ()))
                self.index.add_group(branch.id, title, members)


def _common_start(one: Sequence[str], other: Sequence[str]) -> int:
    for i, (a, b) in enumerate(zip(one, other, strict=False)):
        if a != b:
            return i
    return min(len(one), len(other))


# -- looking at it --------------------------------------------------------------------------


def _state(
    repo: GitRepository, index: RepositoryIndex, repo_id: int, target: Target,
    tips: Mapping[str, str],
) -> IndexState:  # fmt: skip
    return IndexState(
        repository_name(repo.layout.root),
        tuple(branch_state(repo, r, target, tips) for r in index.refs(repo_id).values()),
        index.totals(repo_id), repo.code_allowed, parser_installed(),
    )  # fmt: skip


def branch_state(
    repo: GitRepository, ref: IndexedRef, target: Target, tips: Mapping[str, str]
) -> BranchState:
    current = ref.name == target.ref_name
    tip = target.tip if current else tips.get(ref.name)
    detached = ref.name.startswith("HEAD@")
    behind = 0 if tip in (None, ref.tip) else count_between(repo, ref.tip, tip or "")
    return BranchState(_short(ref.name), ref.stored, ref.total, ref.tip, ref.refreshed_at, current,
                       behind, gone=tip is None and not detached)  # fmt: skip


@contextmanager
def existing_index(
    repository: Path, paths: Paths, settings: Settings, git: Path | None
) -> Iterator[tuple[GitRepository, RepositoryIndex, int]]:
    repo = open_repository(repository, paths=paths, git=git)
    repo.require_history()
    with _index(repo, paths, settings, read_only=True) as index:
        found = index.repository(_text(repo.layout.common_dir)) if index is not None else None
        if index is None or found is None:
            raise IndexNotFoundError("this repository has no index yet", hint=_MAKE_ONE)
        if found[1] != FORMAT:
            raise IndexNotFoundError(
                "the index was made by another version of ChangePlus", hint=_MAKE_ONE
            )
        yield repo, index, found[0]


@dataclass(frozen=True, slots=True)
class StoredCommits:
    """``tests`` are the path, confidence and first reason of the related tests of each commit."""

    commits: list[CommitAnalysis]
    tests: list[list[tuple[str, str, str]]]
    reasons: list[tuple[int, int, Reason]]


def indexed_commits(
    repo: GitRepository, shas: Sequence[str], *, paths: Paths, settings: Settings
) -> StoredCommits | None:
    """These commits as they were indexed, or ``None`` unless all are on one indexed branch and
    their code was read. Never makes or changes an index."""
    try:
        with _index(repo, paths, settings, read_only=True) as index:
            found = index.repository(_text(repo.layout.common_dir)) if index is not None else None
            if index is None or found is None or found[1] != FORMAT:
                return None
            known = index.known(found[0])
            if any(sha not in known or known[sha].code_state != "read" for sha in shas):
                return None
            for ref in index.refs(found[0]).values():
                place = {sha: n for n, sha in enumerate(index.order(ref.id))}
                if not all(sha in place for sha in shas):
                    continue
                read = index.on_branch(ref.id)
                at = {place[sha]: n for n, sha in enumerate(shas)}
                ids = [known[sha].id for sha in shas]
                tests = [
                    [(t["path"], t["confidence"], str(json.loads(t["reasons"])[0]["text"]))
                     for t in read.tests(commit=i) if json.loads(t["reasons"])]
                    for i in ids
                ]  # fmt: skip
                reasons = [
                    (min(at[a], at[b]), max(at[a], at[b]), r) for a, b, r in read.from_code(at)
                ]
                return StoredCommits(index.load(ids), tests, reasons)
    except ChangePlusError:  # damaged, or in use by a newer version: git has everything too
        return None
    return None


def index_state(
    repository: Path, *, paths: Paths, settings: Settings | None = None, git: Path | None = None
) -> IndexState:
    with existing_index(repository, paths, settings or Settings(), git) as (repo, index, repo_id):
        return _state(repo, index, repo_id, read_target(repo), branches(repo))


def delete_index(
    repository: Path, *, paths: Paths, settings: Settings | None = None, git: Path | None = None
) -> str:
    """Remove a repository from the index. Also possible after access was withdrawn."""
    repo = open_repository(repository, paths=paths, git=git)
    common = _text(repo.layout.common_dir)
    with (
        repository_lock(paths, f"index-{repo_key(common)}"),
        _index(repo, paths, settings or Settings()) as index,
    ):
        found = index.repository(common) if index is not None else None
        if index is None or found is None:
            raise IndexNotFoundError("this repository has no index")
        index.require_text_search()
        with index.transaction():
            index.delete_repository(found[0])
    return repository_name(repo.layout.root)


def search_index(
    repository: Path, text: str, *, where: str | None = None, every_branch: bool = False,
    author: str | None = None, since: date | None = None, until: date | None = None,
    limit: int = 20, paths: Paths, settings: Settings | None = None, git: Path | None = None,
) -> IndexSearch:  # fmt: skip
    """The commits of the checked-out branch that contain every word of ``text``."""
    settings = settings or Settings()
    words = tuple(dict.fromkeys(text.split()))
    if not words:
        raise ConfigError("the search text is empty")
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name()).zone
    with existing_index(repository, paths, settings, git) as (repo, index, repo_id):
        if where == "symbols":
            repo.require_code()
        target = read_target(repo)
        refs = index.refs(repo_id)
        own = refs.get(target.ref_name)
        if own is None and not every_branch:
            raise IndexNotFoundError(
                f"the branch {target.display_name} is not in the index yet", hint=_MAKE_ONE
            )
        chosen = [r for r in refs.values() if r is own or every_branch]
        chosen.sort(key=lambda r: r is not own)
        query = IndexQuery(
            words, repo.code_allowed, where, resolve_author(author, settings),
            start_of_day(since, zone) if since else None,
            start_of_day(until + timedelta(days=1), zone) if until else None, limit,
        )  # fmt: skip
        tips = branches(repo)
        return IndexSearch(
            repository_name(repo.layout.root), " ".join(words),
            tuple(branch_state(repo, r, target, tips) for r in chosen),
            tuple(index.search([r.id for r in chosen], query)[0]), repo.code_allowed,
            index.totals(repo_id)["without_code"],
        )  # fmt: skip
