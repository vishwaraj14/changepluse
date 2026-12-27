"""Changed lines and contents of source files. Needs source code access.

Changed lines are read only as positions: the text of a patch is discarded here. Whole files are
returned to the caller, which parses them in memory and keeps names and line numbers.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from changepulse.analysis.languages import CODE_PATHS
from changepulse.collectors.git import GitRepository
from changepulse.models import (
    Commit,
    FileStatus,
    GitOutputLimitError,
    GitParseError,
    GitTimeoutError,
    MissingObjectError,
)

PATCH = ("-r", "-M", "--root", "--always", "--raw", "-p", "--unified=0", "--inter-hunk-context=0",
         "--diff-algorithm=myers", "--full-index", "--text", "--no-color", "--no-ext-diff",
         "--no-textconv")  # fmt: skip
MAX_FILE_BYTES = 1024 * 1024
_BLOB_BATCH = 200
_BATCH_BYTES = 32 * 1024 * 1024
_UNREADABLE = (MissingObjectError, GitTimeoutError, GitOutputLimitError)

_RAW = re.compile(rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}) ([0-9a-f]{40}) ([A-Z])[0-9]{0,3}\t(.*)")
_HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*", re.DOTALL)
_INDEX = re.compile(rb"index ([0-9a-f]{40})\.\.([0-9a-f]{40})(?: [0-7]{6})?")
_ESCAPE = re.compile(rb'\\([abfnrtv"\\]|[0-3][0-7]{2})')
_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t",
            b"v": b"\v", b'"': b'"', b"\\": b"\\"}  # fmt: skip
_REGULAR = {b"100644", b"100755", b"100664"}


@dataclass(frozen=True, slots=True)
class Hunk:
    """One changed place. With a count of 0, nothing is on that side."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int


@dataclass(frozen=True, slots=True)
class CodeDiff:
    """One changed source file. A side is ``None`` when it is absent or not a regular file."""

    path: bytes
    old_path: bytes | None
    old_blob: str | None
    new_blob: str | None
    hunks: tuple[Hunk, ...]


@dataclass(slots=True)
class CodeEvidence:
    diffs: dict[str, tuple[CodeDiff, ...]] = field(default_factory=dict)
    unreadable: set[str] = field(default_factory=set)


def _unquote(name: bytes) -> bytes:
    """git's C-style quoting, used only for names with unusual characters."""
    if not name.startswith(b'"'):
        return name
    if len(name) < 2 or not name.endswith(b'"'):
        raise GitParseError("git's list of changed code has a malformed file name")
    return _ESCAPE.sub(
        lambda m: _ESCAPES.get(m[1]) or bytes([int(m[1], 8)]), name[1:-1]
    )


class _Lines:
    def __init__(self, output: bytes) -> None:
        self._lines = output.split(b"\n")
        if self._lines[-1] == b"":
            self._lines.pop()
        self._next = 0

    def peek(self) -> bytes | None:
        return self._lines[self._next] if self._next < len(self._lines) else None

    def take(self) -> bytes:
        line = self.peek()
        if line is None:
            raise GitParseError("git's list of changed code ended unexpectedly")
        self._next += 1
        return line

    def skip(self, count: int, sign: bytes) -> None:
        """Changed lines, whose text is not kept. Counted, so they cannot imitate a header."""
        for _ in range(count):
            if not self.take().startswith(sign):
                raise GitParseError("a changed place does not have the announced lines")
            if (self.peek() or b"").startswith(b"\\ "):  # no newline at end of file
                self.take()


def _section(lines: _Lines, sides: tuple[bytes, bytes] | None) -> tuple[Hunk, ...]:
    """One ``diff --git`` section. ``sides`` are the contents it must be about."""
    if not lines.take().startswith(b"diff --git "):
        raise GitParseError("git's list of changed code does not line up")
    hunks: list[Hunk] = []
    while (line := lines.peek()) is not None:
        found = _HUNK.fullmatch(line)
        if found is None:
            if hunks or line.startswith((b"diff --git ", b":")) or re.fullmatch(
                rb"[0-9a-f]{40}", line
            ):
                break
            index = _INDEX.fullmatch(lines.take())
            if index and sides is not None and index.groups() != sides:
                raise GitParseError("changed code belongs to another file than expected")
            continue
        lines.take()
        numbers = [1 if n is None else int(n) for n in found.groups()]
        hunk = Hunk(*numbers)
        lines.skip(hunk.old_count, b"-")
        lines.skip(hunk.new_count, b"+")
        hunks.append(hunk)
    return tuple(hunks)


def _one_commit(lines: _Lines) -> tuple[CodeDiff, ...]:
    raw: list[re.Match[bytes]] = []
    while (line := lines.peek()) is not None and line.startswith(b":"):
        found = _RAW.fullmatch(lines.take())
        if found is None:
            raise GitParseError("unexpected entry in git's list of changed code")
        raw.append(found)
    if raw and lines.take() != b"":
        raise GitParseError("git's list of changed code does not line up")
    diffs = []
    for entry in raw:
        old_mode, new_mode, old, new, status, names = entry.groups()
        paths = [_unquote(n) for n in names.split(b"\t")]
        two = status in (FileStatus.RENAMED.value.encode(), FileStatus.COPIED.value.encode())
        if len(paths) != (2 if two else 1):
            raise GitParseError("unexpected file names in git's list of changed code")
        if status == FileStatus.TYPE_CHANGED.value.encode():  # shown as a deletion and an addition
            hunks = _section(lines, None) + _section(lines, None)
        else:
            hunks = _section(lines, (old, new))
        diffs.append(CodeDiff(
            paths[-1], paths[0] if two else None,
            old.decode() if old_mode in _REGULAR else None,
            new.decode() if new_mode in _REGULAR else None, hunks,
        ))  # fmt: skip
    return tuple(diffs)


def parse_patches(output: bytes, expected: Sequence[str]) -> dict[str, tuple[CodeDiff, ...]]:
    """Parse ``diff-tree --stdin``: each commit's SHA, its files, then the places that changed."""
    lines = _Lines(output)
    result = {}
    for sha in expected:
        if lines.take() != sha.encode("ascii"):
            raise GitParseError(f"git's list of changed code does not line up at commit {sha}")
        result[sha] = _one_commit(lines)
    if lines.peek() is not None:
        raise GitParseError("git's list of changed code has unexpected extra data")
    return result


def read_code_changes(
    repo: GitRepository, commits: Sequence[Commit], boundaries: frozenset[str]
) -> CodeEvidence:
    """Changed places in the source files of ``commits``. A merge is compared with its first
    parent. A shallow boundary has nothing to compare with, so it is unreadable."""
    evidence = CodeEvidence()
    evidence.unreadable |= {c.sha for c in commits if c.sha in boundaries}
    usable = [c for c in commits if c.sha not in boundaries]
    for commit in usable:
        if commit.is_merge:
            try:
                out = repo.run("diff-tree", *PATCH, commit.parents[0], commit.sha, "--",
                               *CODE_PATHS).stdout  # fmt: skip
            except _UNREADABLE:
                evidence.unreadable.add(commit.sha)
                continue
            head = f"{commit.sha}\n".encode()
            evidence.diffs.update(parse_patches(head + out, [commit.sha]))

    def read(shas: Sequence[str]) -> None:
        out = repo.run("diff-tree", "--stdin", *PATCH, "--", *CODE_PATHS, shas=shas).stdout
        evidence.diffs.update(parse_patches(out, shas))

    evidence.unreadable |= _halving([c.sha for c in usable if not c.is_merge], read)
    return evidence


def _halving(shas: Sequence[str], read: Callable[[Sequence[str]], None]) -> set[str]:
    """Read everything, splitting on failure. Returns what cannot be read even alone."""
    if not shas:
        return set()
    try:
        read(shas)
    except _UNREADABLE:
        if len(shas) == 1:
            return set(shas)
        middle = len(shas) // 2
        return _halving(shas[:middle], read) | _halving(shas[middle:], read)
    return set()


@dataclass(slots=True)
class Contents:
    found: dict[str, bytes] = field(default_factory=dict)
    too_large: set[str] = field(default_factory=set)


def read_contents(repo: GitRepository, blobs: Sequence[str]) -> Contents:
    """File contents up to ``MAX_FILE_BYTES`` each. Those in neither result are missing."""
    repo.require_code()
    contents = Contents()
    sizes: dict[str, int] = {}

    def measure(shas: Sequence[str]) -> None:
        for line in repo.run("cat-file", "--batch-check", shas=shas).stdout.splitlines():
            parts = line.split(b" ")
            if len(parts) == 3 and parts[1] == b"blob":
                sizes[parts[0].decode("ascii")] = int(parts[2])

    def read(shas: Sequence[str]) -> None:
        contents.found.update(_parse_contents(
            repo.run("cat-file", "--batch", shas=shas).stdout, shas))  # fmt: skip

    wanted = list(dict.fromkeys(blobs))
    for start in range(0, len(wanted), _BLOB_BATCH):
        _halving(wanted[start : start + _BLOB_BATCH], measure)
    batch: list[str] = []
    total = 0
    for sha, size in sizes.items():
        if size > MAX_FILE_BYTES:
            contents.too_large.add(sha)
            continue
        if batch and (total + size > _BATCH_BYTES or len(batch) >= _BLOB_BATCH):
            _halving(batch, read)
            batch, total = [], 0
        batch.append(sha)
        total += size
    _halving(batch, read)
    return contents


def _parse_contents(output: bytes, expected: Sequence[str]) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    at = 0
    for sha in expected:
        end = output.find(b"\n", at)
        header = output[at:end].split(b" ")
        if end < 0 or header[0] != sha.encode("ascii"):
            raise GitParseError("git's file contents do not line up")
        at = end + 1
        if header[1:] == [b"missing"]:
            continue
        if len(header) != 3 or header[1] != b"blob" or not header[2].isdigit():
            raise GitParseError("git returned something other than a file")
        size = int(header[2])
        if output[at + size : at + size + 1] != b"\n":
            raise GitParseError("git's file contents ended unexpectedly")
        found[sha] = output[at : at + size]
        at += size + 1
    if at != len(output):
        raise GitParseError("git's file contents have unexpected extra data")
    return found
