"""Changed files: names, status and line counts.

git compares file contents to count lines; ChangePulse only ever receives the counts.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from changepulse.collectors.git import GitRepository
from changepulse.models import (
    Commit,
    FileChange,
    FileStatus,
    GitOutputLimitError,
    GitParseError,
    GitTimeoutError,
    IncompleteReason,
    InvalidModelError,
    MissingObjectError,
)

_SAFE = ("--no-ext-diff", "--no-textconv")
FULL = ("-z", "-r", "-M", "--root", "--always", "--raw", "--numstat", *_SAFE)
NAMES_ONLY = ("-z", "-r", "--root", "--always", "--raw", *_SAFE)

_RAW = re.compile(rb":[0-7]{6} [0-7]{6} [0-9a-f]{40} [0-9a-f]{40} ([A-Z])([0-9]{0,3})")
_COUNTS = re.compile(rb"([0-9]+|-)\t([0-9]+|-)\t(.*)", re.DOTALL)
_STATUS = {status.value.encode("ascii"): status for status in FileStatus}
_TWO_PATHS = {FileStatus.RENAMED, FileStatus.COPIED}
_UNREADABLE = (MissingObjectError, GitTimeoutError, GitOutputLimitError)


@dataclass(slots=True)
class FileEvidence:
    """Changed files per commit, and what could not be read."""

    changes: dict[str, tuple[FileChange, ...]] = field(default_factory=dict)
    incomplete: dict[str, IncompleteReason] = field(default_factory=dict)
    git_complained: set[str] = field(default_factory=set)


class _Tokens:
    """git's NUL-separated output, read strictly in order."""

    def __init__(self, output: bytes) -> None:
        self._items = output.split(b"\0")
        if self._items[-1] == b"":
            self._items.pop()
        self._next = 0

    def peek(self) -> bytes | None:
        return self._items[self._next] if self._next < len(self._items) else None

    def take(self) -> bytes:
        item = self.peek()
        if item is None:
            raise GitParseError("git's list of changed files ended unexpectedly")
        self._next += 1
        return item


def _read_entries(tokens: _Tokens, sha: str, *, counted: bool) -> tuple[FileChange, ...]:
    """All entries of one commit: every status line first, then every count line."""
    names: list[tuple[FileStatus, bytes, bytes | None]] = []
    while (item := tokens.peek()) is not None and item.startswith(b":"):
        match = _RAW.fullmatch(tokens.take())
        status = _STATUS.get(match[1]) if match else None
        if status is None:
            raise GitParseError(f"unexpected changed-file entry in commit {sha}")
        first = tokens.take()
        names.append((status, tokens.take(), first) if status in _TWO_PATHS
                     else (status, first, None))  # fmt: skip
    changes = []
    for seq, (status, path, old) in enumerate(names):
        added = deleted = None
        if counted:
            match = _COUNTS.fullmatch(tokens.take())
            if match is None:
                raise GitParseError(f"unexpected line-count entry in commit {sha}")
            found = (match[3], None) if match[3] else (tokens.take(), tokens.take())[::-1]
            if found != (path, old):
                raise GitParseError(f"file names and line counts disagree in commit {sha}")
            if match[1] != b"-":
                added, deleted = int(match[1]), int(match[2])
        try:
            changes.append(FileChange(sha, seq, path, status, added, deleted, old, counted))
        except InvalidModelError as exc:
            raise GitParseError(f"invalid changed-file entry in commit {sha}") from exc
    return tuple(changes)


def parse_changes(
    output: bytes, expected: Sequence[str], *, counted: bool = True
) -> dict[str, tuple[FileChange, ...]]:
    """Parse ``diff-tree --stdin``: each commit's SHA, then its entries.

    A file named like a SHA is never mistaken for a header, because names are only read
    where an entry says a name follows.
    """
    tokens = _Tokens(output)
    result = {}
    for sha in expected:
        if tokens.take() != sha.encode("ascii"):
            raise GitParseError(f"git's list of changed files does not line up at commit {sha}")
        result[sha] = _read_entries(tokens, sha, counted=counted)
    if tokens.peek() is not None:
        raise GitParseError("git's list of changed files has unexpected extra data")
    return result


def read_changes(
    repo: GitRepository, commits: Sequence[Commit], boundaries: frozenset[str]
) -> FileEvidence:
    """Changed files for one batch of commits.

    A merge is compared with its first parent. A shallow boundary has nothing to compare
    with, so it gets no file list instead of one that calls every file new.
    """
    evidence = FileEvidence()
    ordinary = []
    for commit in commits:
        if commit.sha in boundaries:
            evidence.changes[commit.sha] = ()
            evidence.incomplete[commit.sha] = IncompleteReason.SHALLOW_BOUNDARY
        elif commit.is_merge:
            _read_merge(repo, commit, evidence)
        else:
            ordinary.append(commit.sha)
    _read_batch(repo, ordinary, evidence)
    return evidence


def _read_batch(repo: GitRepository, shas: Sequence[str], evidence: FileEvidence) -> None:
    """Read a batch, halving it to find the commits whose evidence cannot be read."""
    if not shas:
        return
    try:
        result = repo.run("diff-tree", "--stdin", *FULL, shas=shas)
    except _UNREADABLE:
        if len(shas) > 1:
            middle = len(shas) // 2
            _read_batch(repo, shas[:middle], evidence)
            _read_batch(repo, shas[middle:], evidence)
            return
        _read_names(repo, shas[0], None, evidence)
        return
    evidence.changes.update(parse_changes(result.stdout, shas))
    if result.reported_problem:
        evidence.git_complained.update(shas)


def _read_merge(repo: GitRepository, commit: Commit, evidence: FileEvidence) -> None:
    pair = (commit.parents[0], commit.sha)
    try:
        result = repo.run("diff-tree", *FULL, *pair)
    except _UNREADABLE:
        _read_names(repo, commit.sha, commit.parents[0], evidence)
        return
    evidence.changes[commit.sha] = _parse_pair(result.stdout, commit.sha, counted=True)
    if result.reported_problem:
        evidence.git_complained.add(commit.sha)


def _parse_pair(output: bytes, sha: str, *, counted: bool) -> tuple[FileChange, ...]:
    return parse_changes(sha.encode("ascii") + b"\0" + output, [sha], counted=counted)[sha]


def _read_names(
    repo: GitRepository, sha: str, parent: str | None, evidence: FileEvidence
) -> None:
    """Second best: which files changed, without line counts or rename detection."""
    try:
        if parent is None:
            output = repo.run("diff-tree", "--stdin", *NAMES_ONLY, shas=[sha]).stdout
            evidence.changes.update(parse_changes(output, [sha], counted=False))
        else:
            output = repo.run("diff-tree", *NAMES_ONLY, parent, sha).stdout
            evidence.changes[sha] = _parse_pair(output, sha, counted=False)
        evidence.incomplete[sha] = IncompleteReason.LINE_COUNTS_MISSING
    except _UNREADABLE:
        evidence.changes[sha] = ()
        evidence.incomplete[sha] = IncompleteReason.FILE_LIST_MISSING
