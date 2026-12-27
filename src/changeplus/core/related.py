"""Relationships in the code: the tests of changed symbols, and commits that build on each other."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from changeplus.analysis.grouping import Facts, Reason
from changeplus.analysis.languages import language_of
from changeplus.analysis.parsing import Source, parse_all
from changeplus.analysis.related_tests import (
    Changed,
    Related,
    RelatedTest,
    find_related,
    is_test,
)
from changeplus.analysis.resolve import Tree, View, is_index
from changeplus.analysis.symbols import SymbolStatus
from changeplus.analysis.syntax import Parsed
from changeplus.collectors.git import GitRepository, open_repository
from changeplus.collectors.patches import read_contents
from changeplus.collectors.ranges import brought_in
from changeplus.collectors.trees import source_files
from changeplus.config.paths import Paths
from changeplus.core.changes import (
    ChangeAnalysis,
    ChangesRequest,
    CommitAnalysis,
    Level,
    analyze,
)
from changeplus.models import Commit, FileStatus, GitError

MAX_TESTS = 3000
_BATCH = 20


def _old_path(item: CommitAnalysis, index: int) -> str:
    file = item.files[index].file
    raw = file.old_path_bytes or file.path_bytes
    return raw.decode("utf-8", "backslashreplace")


def _changed(item: CommitAnalysis, *, removed: bool) -> list[Changed]:
    return [
        Changed(_old_path(item, i) if removed else f.file.path_display, s.symbol.name, removed)
        for i, f in enumerate(item.files) for s in f.symbols
        if (s.status is SymbolStatus.REMOVED) is removed
    ]  # fmt: skip


class CodeMap:
    """The source files of each commit, parsed once for every distinct content."""

    def __init__(self, repo: GitRepository) -> None:
        self._repo = repo
        self._parsed: dict[tuple[str, str], Parsed | None] = {}
        self._trees: dict[str, Tree | None] = {}
        self._views: dict[tuple[str, str, int], View] = {}
        self._layout: dict[str, int] = {}
        self._layouts: dict[tuple[object, ...], int] = {}

    def load(self, wanted: Mapping[str, Sequence[str]]) -> None:
        """Read these commits. The values are paths to parse besides tests and index files."""
        self._trees, listed = {}, {}
        for sha in wanted:
            try:
                listed[sha] = source_files(self._repo, sha)
            except GitError:  # cut off, or not in this clone
                self._trees[sha] = None
        need: dict[tuple[str, str], None] = {}
        chosen: dict[str, list[str]] = {}
        for sha, files in listed.items():
            tests = sorted(p for p in files if is_test(p))[:MAX_TESTS]
            paths = {*tests, *(p for p in files if is_index(p)), *(set(wanted[sha]) & set(files))}
            chosen[sha] = sorted(paths)
            need.update(dict.fromkeys((files[p], language_of(p) or "") for p in chosen[sha]))
        self._parse([key for key in need if key not in self._parsed])
        for sha, files in listed.items():
            parsed = {p: found for p in chosen[sha]
                      if (found := self._parsed.get((files[p], language_of(p) or "")))}  # fmt: skip
            self._trees[sha] = Tree(files, parsed)
            # What an import leads to depends only on these.
            layout = (frozenset(files), *((p, files[p]) for p in sorted(files) if is_index(p)))
            self._layout[sha] = self._layouts.setdefault(layout, len(self._layouts))

    def forget(self) -> None:
        """Keep only what the commits read last need, so that a long history fits in memory."""
        trees = [t for t in self._trees.values() if t is not None]
        used = {(t.files[p], language_of(p) or "") for t in trees for p in t.parsed}
        self._parsed = {key: self._parsed[key] for key in used if key in self._parsed}
        self._views.clear()

    def _parse(self, keys: Sequence[tuple[str, str]]) -> None:
        contents = read_contents(self._repo, [blob for blob, _ in keys]).found if keys else {}
        ready = [k for k in keys if k[0] in contents]
        answers = parse_all([Source(lang, contents[blob], references=True) for blob, lang in ready])
        self._parsed.update(dict.fromkeys(keys))
        for key, answer in zip(ready, answers, strict=True):
            self._parsed[key] = answer if isinstance(answer, Parsed) else None

    def tree(self, sha: str) -> Tree | None:
        return self._trees.get(sha)

    def view(self, sha: str, path: str) -> View | None:
        tree = self._trees.get(sha)
        if tree is None or path not in tree.parsed:
            return None
        key = (path, tree.files[path], self._layout[sha])
        if key not in self._views:
            self._views[key] = View(tree, path)
        return self._views[key]


def _batches(
    repo: GitRepository, items: Sequence[CommitAnalysis], positions: Sequence[int],
    code: CodeMap | None = None,
) -> Iterator[tuple[CodeMap, Sequence[int]]]:
    """The commits a few at a time, with their code loaded."""
    code = code or CodeMap(repo)
    for start in range(0, len(positions), _BATCH):
        batch = positions[start : start + _BATCH]
        wanted: dict[str, list[str]] = {}
        for item in (items[i] for i in batch):
            wanted.setdefault(item.commit.sha, []).extend(
                f.file.path_display for f in item.files if f.language
            )
            if item.commit.parents and _changed(item, removed=True):
                wanted.setdefault(item.commit.parents[0], [])
        code.load(wanted)
        yield code, batch


def _tests_of(code: CodeMap, item: CommitAnalysis) -> Related:
    paths = frozenset(f.file.path_display for f in item.files)
    result = Related(searched=True)
    found: list[RelatedTest] = []
    versions = [(item.commit.sha, False)]
    if item.commit.parents and _changed(item, removed=True):
        versions.append((item.commit.parents[0], True))
    for sha, before in versions:
        tree = code.tree(sha)
        if tree is None:
            result.searched = False
            continue
        result.unread += sum(is_test(p) and p not in tree.parsed for p in tree.files)
        old_paths = frozenset(_old_path(item, i) for i in range(len(item.files)))
        found += find_related(
            tree, lambda path, sha=sha: code.view(sha, path),  # type: ignore[misc]
            _changed(item, removed=before), old_paths if before else paths, before=before,
        )  # fmt: skip
    # A test that fits both versions is about the one that exists now.
    now = {t.path for t in found if not t.before}
    result.tests = tuple(t for t in found if not t.before or t.path not in now)
    return result


# -- commits ----------------------------------------------------------------------


@dataclass(slots=True)
class _Files:
    """One number for each file, kept when it is renamed. A path used again is a new file."""

    now: dict[str, int] = field(default_factory=dict)
    count: int = 0

    def _new(self, path: str) -> int:
        self.count += 1
        self.now[path] = self.count
        return self.count

    def take(self, item: CommitAnalysis) -> list[int]:
        ids: list[int] = [0] * len(item.files)
        gone = []
        moved: dict[int, int] = {}
        for i, analysis in enumerate(item.files):  # leave the old places first: files can swap
            if analysis.file.status is FileStatus.RENAMED:
                old = _old_path(item, i)
                moved[i] = self.now.get(old) or self._new(old)
                del self.now[old]
        for i, analysis in enumerate(item.files):
            path, status = analysis.file.path_display, analysis.file.status
            if i in moved:
                self.now[path] = ids[i] = moved[i]
            elif status in (FileStatus.ADDED, FileStatus.COPIED):
                ids[i] = self._new(path)
            else:
                ids[i] = self.now.get(path) or self._new(path)
            if status is FileStatus.DELETED:
                gone.append(path)
        for path in gone:
            self.now.pop(path, None)
        return ids


@dataclass(frozen=True, slots=True)
class Relationships:
    facts: tuple[Facts, ...]
    reasons: tuple[tuple[int, int, Reason], ...]
    tests: tuple[Related, ...]


def facts_of(
    items: Sequence[CommitAnalysis], brought: Callable[[Commit], tuple[str, ...]]
) -> tuple[list[Facts], list[dict[int, str]]]:
    """What grouping needs, and where each file is after each commit. ``items`` are oldest first."""
    files = _Files()
    facts: list[Facts] = []
    paths_of: list[dict[int, str]] = []
    for item in items:
        commit = item.commit
        ids = [0] * len(item.files) if commit.is_merge else files.take(item)
        facts.append(Facts(
            commit.sha, commit.subject, commit.body, commit.is_merge, not commit.parents,
            brought(commit),
            {} if commit.is_merge else
            {n: f.file.path_display for n, f in zip(ids, item.files, strict=True)},
            {} if commit.is_merge else
            {(n, s.symbol.name): s.status.value
             for n, f in zip(ids, item.files, strict=True) for s in f.symbols},
        ))  # fmt: skip
        paths_of.append({n: path for path, n in files.now.items()})
    return facts, paths_of


def relate(
    repo: GitRepository, items: Sequence[CommitAnalysis], *, since: int = 0,
    brought: Callable[[Commit], tuple[str, ...]] | None = None, code: CodeMap | None = None,
) -> Relationships:  # fmt: skip
    """``items`` are oldest first. Those before ``since`` are context: they can be the older side of
    a reason, but their own code is not read. ``code`` keeps what was parsed for the next call."""
    facts, paths_of = facts_of(items, brought or (lambda commit: brought_by(repo, commit)))
    tests = [_not_searched(item) for item in items]
    reasons: list[tuple[int, int, Reason]] = []
    readable = [i for i in _readable(repo, items) if i >= since and not items[i].commit.is_merge]
    for loaded, batch in _batches(repo, items, readable, code):
        for i in batch:
            tests[i] = _tests_of(loaded, items[i])
            reasons += _uses(loaded, items, facts, paths_of[i], i)
    return Relationships(tuple(facts), tuple(reasons), tuple(tests))


def related_tests(repo: GitRepository, items: Sequence[CommitAnalysis]) -> tuple[Related, ...]:
    tests = [_not_searched(item) for item in items]
    for code, batch in _batches(repo, items, _readable(repo, items)):
        for i in batch:
            tests[i] = _tests_of(code, items[i])
    return tuple(tests)


def analyze_with_tests(
    request: ChangesRequest, *, paths: Paths, git: Path | None = None
) -> ChangeAnalysis:
    """``analyze``, and the tests related to each commit."""
    result = analyze(request, paths=paths, git=git)
    repo = open_repository(request.repository, paths=paths, git=git)
    return replace(result, tests=related_tests(repo, result.commits))


def _readable(repo: GitRepository, items: Sequence[CommitAnalysis]) -> list[int]:
    """The commits with at least one parsed file."""
    return [i for i, item in enumerate(items)
            if repo.code_allowed and any(f.level is Level.SYNTAX for f in item.files)]  # fmt: skip


def _not_searched(item: CommitAnalysis) -> Related:
    return Related(searched=not any(f.language for f in item.files))


def brought_by(repo: GitRepository, commit: Commit) -> tuple[str, ...]:
    try:
        return brought_in(repo, commit)
    except GitError:  # a parent is not in this clone
        return ()


def _uses(
    code: CodeMap, items: Sequence[CommitAnalysis], facts: Sequence[Facts],
    paths: Mapping[int, str], position: int,
) -> Iterator[tuple[int, int, Reason]]:  # fmt: skip
    """Lines this commit changed that use a symbol an earlier one added or changed."""
    if facts[position].broad or facts[position].merge:
        return
    earlier: dict[str, dict[str, list[tuple[int, str]]]] = {}
    for i, before in enumerate(facts[:position]):
        for (file, name), status in {} if before.broad else before.symbols.items():
            path = paths.get(file)
            if path is not None and status != "removed" and not is_test(path):
                earlier.setdefault(path, {}).setdefault(name, []).append((i, status))
    for analysis in items[position].files:
        path = analysis.file.path_display
        view = code.view(facts[position].sha, path) if analysis.hunks else None
        if view is None:
            continue
        lines = {n for h in analysis.hunks for n in range(h.new_start, h.new_start + h.new_count)}
        for source in sorted(set(view.files) & earlier.keys()):
            for name, commits in earlier[source].items():
                found = view.mention(source, name, lines)
                if found is None or not found.exact:
                    continue
                for i, status in commits:
                    yield i, position, _use(path, source, name, found.lines, status,
                                            focused=facts[i].focused)  # fmt: skip


def _use(
    path: str, source: str, name: str, lines: tuple[int, ...], status: str, *, focused: bool
) -> Reason:  # fmt: skip
    added = status == "added"
    what = "tests" if is_test(path) else "uses"
    shown = ", ".join(map(str, lines[:5]))
    text = (f"changed line{'s' if len(lines) > 1 else ''} {shown} of {path} "
            f"{'use' if len(lines) > 1 else 'uses'} {name} from {source}, which the other commit "
            f"{status}")  # fmt: skip
    details = {"path": path, "lines": list(lines), "symbol": name, "source": source}
    code = f"{what}_{'added' if added else 'changed'}"
    return Reason(code, "code", added and focused, text, details)
