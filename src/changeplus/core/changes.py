"""What changed inside the source files of chosen commits.

Three kinds of evidence, each marked: *metadata* (git's list of files), *diff* (which lines
changed) and *syntax* (which functions, classes and methods those lines belong to). When one cannot
be had, the ones before it stay and the reason is given. Nothing here says what a change means.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from changeplus.analysis.languages import is_private, language_of
from changeplus.analysis.parsing import Source, parse_all, parser_installed
from changeplus.analysis.related_tests import Related
from changeplus.analysis.symbols import SymbolChange, compare, outside
from changeplus.analysis.syntax import Parsed
from changeplus.collectors.collect import Collected, collect
from changeplus.collectors.git import GitRepository, open_repository
from changeplus.collectors.patches import CodeDiff, Hunk, read_code_changes, read_contents
from changeplus.collectors.ranges import between, latest_commits, read_target
from changeplus.config.paths import Paths
from changeplus.models import (
    CollectionWarning,
    Commit,
    ConfigError,
    FileChange,
    RangeTooLargeError,
)
from changeplus.reports.snapshot import repository_name
from changeplus.security.paths import shallow_boundaries

MAX_COMMITS = 200
MAX_FILES = 300  # source files parsed for one commit
_BATCH = 25


class Level(StrEnum):
    """How deeply a file was looked at. Each level includes the ones before it."""

    METADATA = "metadata"
    DIFF = "diff"
    SYNTAX = "syntax"


LIMITATIONS = {
    "code_access_required": "You have not allowed reading source code here, so only file names "
    "and line counts are known. To allow it, run changeplus init --code.",
    "parser_not_installed": "The parsers are not installed, so changed lines are known but not "
    "the functions and classes they belong to. Install changeplus-dev[code-intelligence].",
    "language_not_supported": "This kind of file is not parsed. Python, JavaScript and TypeScript "
    "are.",
    "private_file": "Files with this name often hold credentials, so they are never opened.",
    "content_missing": "The content is not in this clone. ChangePlus does not download it.",
    "too_large": "The file is larger than 1 MB, so it was not parsed.",
    "too_many_files": f"Only the first {MAX_FILES} source files of a commit are parsed.",
    "too_many_symbols": "The file has too many functions and classes to compare.",
    "syntax_errors": "The file has code the parser does not understand, so functions and classes "
    "may be missing or shown wrongly.",
    "parser_failed": "The parser stopped working on this file.",
    "parser_gave_up": "The parser failed on several files, so this one was not tried.",
}


@dataclass(frozen=True, slots=True)
class FileAnalysis:
    file: FileChange
    level: Level = Level.METADATA
    language: str | None = None
    hunks: tuple[Hunk, ...] = ()
    symbols: tuple[SymbolChange, ...] = ()
    outside: tuple[Hunk, ...] = ()
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CommitAnalysis:
    commit: Commit
    files: tuple[FileAnalysis, ...]


@dataclass(frozen=True, slots=True)
class ChangeAnalysis:
    repository: str
    ref: str
    selection: str
    commits: tuple[CommitAnalysis, ...]  # oldest first
    warnings: tuple[CollectionWarning, ...]
    tests: tuple[Related, ...] | None = None  # one for each commit, if they were asked for

    def limitations(self) -> dict[str, int]:
        """Each reason that applies, and for how many files."""
        found = [r for c in self.commits for f in c.files for r in f.limitations]
        return {reason: found.count(reason) for reason in LIMITATIONS if reason in found}


@dataclass(frozen=True, slots=True)
class ChangesRequest:
    """One commit (by default the newest), a range, or the last commits."""

    repository: Path
    ref: str | None = None
    from_ref: str | None = None  # not included
    to_ref: str | None = None  # included
    last: int | None = None

    def __post_init__(self) -> None:
        in_range = self.from_ref is not None or self.to_ref is not None
        if (self.ref is not None) + in_range + (self.last is not None) > 1:
            raise ConfigError("choose one commit, a commit range, or the last commits, not several")
        if in_range and self.from_ref is None:
            raise ConfigError("a commit range needs a starting commit")
        if self.last is not None and not 1 <= self.last <= MAX_COMMITS:
            raise ConfigError(f"the number of commits must be between 1 and {MAX_COMMITS}")


def analyze(request: ChangesRequest, *, paths: Paths, git: Path | None = None) -> ChangeAnalysis:
    repo = open_repository(request.repository, paths=paths, git=git)
    repo.require_history()
    target = read_target(repo)
    warnings: tuple[CollectionWarning, ...] = ()
    if request.from_ref is not None:
        end = request.to_ref or "HEAD"
        chosen = between(repo, repo.resolve_ref(request.from_ref), repo.resolve_ref(end))
        shas, warnings = chosen.shas, chosen.warnings
        selection = f"commits after {request.from_ref}, up to and including {end}"
        if len(shas) > MAX_COMMITS:
            raise RangeTooLargeError(
                f"the range has {len(shas)} commits, and at most {MAX_COMMITS} can be analyzed",
                hint="choose a later start",
            )
    elif request.last is not None:
        shas = latest_commits(repo, target.tip, request.last)[::-1] if target.tip else ()
        selection = f"the last {request.last} commits"
    else:
        shas = (repo.resolve_ref(request.ref or "HEAD"),)
        selection = f"commit {request.ref or 'HEAD'}"
    commits, more = analyze_commits(repo, shas)
    return ChangeAnalysis(repository_name(repo.layout.root), target.display_name, selection,
                          commits, (*warnings, *more))  # fmt: skip


def analyze_commits(
    repo: GitRepository, shas: Sequence[str]
) -> tuple[tuple[CommitAnalysis, ...], tuple[CollectionWarning, ...]]:
    found = collect(repo, shas)
    files: dict[str, list[FileChange]] = {c.sha: [] for c in found.commits}
    for change in found.file_changes:
        files[change.sha].append(change)
    result: list[CommitAnalysis] = []
    for start in range(0, len(found.commits), _BATCH):
        batch = found.commits[start : start + _BATCH]
        result += _analyze_batch(repo, batch, files)
    return tuple(result), found.warnings


def without_code(found: Collected) -> tuple[CommitAnalysis, ...]:
    """Commits with what git's list of files alone says, even if reading code is allowed."""
    files: dict[str, list[FileAnalysis]] = {c.sha: [] for c in found.commits}
    for change in found.file_changes:
        files[change.sha].append(_start(change))
    return tuple(CommitAnalysis(c, tuple(files[c.sha])) for c in found.commits)


def _start(change: FileChange) -> FileAnalysis:
    """What is known from git's list of files alone."""
    path = change.path_display
    language = language_of(path)
    before = change.old_path_bytes
    if language is None and before is not None:
        language = language_of(before.decode("utf-8", "backslashreplace"))
    if is_private(path):
        return FileAnalysis(change, limitations=("private_file",))
    if language is None:
        return FileAnalysis(change, limitations=("language_not_supported",))
    return FileAnalysis(change, language=language)


def _limited(analysis: FileAnalysis, reason: str) -> FileAnalysis:
    return replace(analysis, limitations=(*analysis.limitations, reason))


def _analyze_batch(
    repo: GitRepository, commits: Sequence[Commit], files: dict[str, list[FileChange]]
) -> list[CommitAnalysis]:
    known = {c.sha: [_start(f) for f in files[c.sha]] for c in commits}
    reason = None if repo.code_allowed else "code_access_required"
    diffs: dict[tuple[str, int], CodeDiff] = {}
    if reason is None:
        boundaries = shallow_boundaries(repo.layout) if repo.layout.shallow else frozenset[str]()
        evidence = read_code_changes(repo, commits, boundaries)
        for sha, analyses in known.items():
            for index, analysis in enumerate(analyses):
                diff = _matching(analysis.file, evidence.diffs.get(sha, ()))
                if analysis.language is not None and diff is not None:
                    diffs[(sha, index)] = diff
                    analyses[index] = replace(analysis, level=Level.DIFF, hunks=diff.hunks)
        reason = "content_missing"
    for sha, analyses in known.items():
        for index, analysis in enumerate(analyses):
            if analysis.language is not None and (sha, index) not in diffs:
                analyses[index] = _limited(analysis, reason)
    _add_symbols(repo, known, diffs)
    return [CommitAnalysis(c, tuple(known[c.sha])) for c in commits]


def _matching(file: FileChange, diffs: Sequence[CodeDiff]) -> CodeDiff | None:
    """The two lists can pair renames differently, because one holds only source files."""
    same = next((d for d in diffs if d.path == file.path_bytes), None)
    if same is None and file.old_path_bytes is not None:
        same = next((d for d in diffs if d.path == file.old_path_bytes), None)
    return same


def _add_symbols(
    repo: GitRepository, known: dict[str, list[FileAnalysis]],
    diffs: dict[tuple[str, int], CodeDiff],
) -> None:  # fmt: skip
    chosen = {}
    counts: dict[str, int] = {}
    installed = parser_installed()
    for (sha, index), diff in diffs.items():
        counts[sha] = counts.get(sha, 0) + 1
        if not installed or counts[sha] > MAX_FILES:
            why = "too_many_files" if installed else "parser_not_installed"
            known[sha][index] = _limited(known[sha][index], why)
        else:
            chosen[(sha, index)] = diff

    # (content, language) for both sides of every file. The same pair is parsed only once.
    sides: dict[tuple[str, int], list[tuple[str, str] | None]] = {}
    for key, diff in chosen.items():
        new_language = language_of(diff.path.decode("utf-8", "backslashreplace"))
        old_language = language_of((diff.old_path or diff.path).decode("utf-8", "backslashreplace"))
        sides[key] = [
            (blob, language) if blob is not None and language is not None else None
            for blob, language in ((diff.old_blob, old_language), (diff.new_blob, new_language))
        ]
    wanted = list(dict.fromkeys(s for pair in sides.values() for s in pair if s is not None))
    contents = read_contents(repo, [blob for blob, _ in wanted]) if wanted else None
    answers: dict[tuple[str, str], Parsed | str] = {}
    if contents is not None:
        ready = [side for side in wanted if side[0] in contents.found]
        parsed = parse_all([Source(lang, contents.found[blob]) for blob, lang in ready])
        answers.update(zip(ready, parsed, strict=True))
        for side in wanted:
            answers.setdefault(
                side, "too_large" if side[0] in contents.too_large else "content_missing"
            )
    for (sha, index), pair in sides.items():
        both = [answers[side] if side is not None else Parsed((), False) for side in pair]
        known[sha][index] = _with_symbols(known[sha][index], *both)


def _with_symbols(analysis: FileAnalysis, old: Parsed | str, new: Parsed | str) -> FileAnalysis:
    for side in (new, old):
        if isinstance(side, str):
            return _limited(analysis, side)
    assert isinstance(old, Parsed) and isinstance(new, Parsed)  # noqa: S101
    changes = compare(old.symbols, new.symbols)
    done = replace(analysis, level=Level.SYNTAX, symbols=changes,
                   outside=outside(analysis.hunks, changes))  # fmt: skip
    return _limited(done, "syntax_errors") if old.syntax_errors or new.syntax_errors else done
