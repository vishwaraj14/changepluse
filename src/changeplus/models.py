"""Core data models and error types.

Everything here is a frozen dataclass with validation in ``__post_init__`` and no I/O.
Instants are always timezone-aware UTC ``datetime`` values; a commit's own recorded
offset is kept separately in :class:`GitTimestamp` because Git allows offsets that
Python's ``timezone`` cannot represent (for example ``+9959``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any, ClassVar

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ChangePlusError(Exception):
    """Base error. Every error has a stable ``code``, a readable message and a hint."""

    code: ClassVar[str] = "error"

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, str | None]:
        """Structured form used by the CLI and, later, by MCP tool errors."""
        return {"code": self.code, "message": self.message, "hint": self.hint}

    def __str__(self) -> str:
        return self.message if self.hint is None else f"{self.message} (hint: {self.hint})"


class InvalidModelError(ChangePlusError, ValueError):
    """A model was constructed with invalid data."""

    code = "invalid_model"


class ConfigError(ChangePlusError):
    """A configuration file or value is invalid."""

    code = "config_invalid"


class DateError(ChangePlusError, ValueError):
    """A date, timestamp or timezone is invalid."""

    code = "invalid_date"


class StorageError(ChangePlusError):
    """The local SQLite history could not be read or written."""

    code = "storage_error"


class HistoryUnavailableError(ChangePlusError):
    """A feature needs stored history, but storage is turned off (no-history mode)."""

    code = "history_unavailable"


class ReportNotFoundError(ChangePlusError):
    """No stored report matches the request."""

    code = "report_not_found"


class IndexNotFoundError(ReportNotFoundError):
    """There is no repository index, or it does not have the wanted branch."""

    code = "index_not_found"


class ReleaseError(ChangePlusError):
    """A release draft cannot be made, changed or approved."""

    code = "release_not_ready"


class ConsentRequiredError(ChangePlusError):
    """The developer has not agreed to share this release's messages with an agent."""

    code = "consent_required"


class RunInProgressError(ChangePlusError):
    """Another ChangePlus run holds this repository's lock."""

    code = "run_in_progress"


class PersistError(ChangePlusError):
    """Report files could not be written or validated."""

    code = "persist_failed"


class GitError(ChangePlusError):
    """git could not be run, or a git command failed.

    Messages are always written by ChangePlus. git's own error text is never included,
    because it can hold content of files the repository names.
    """

    code = "git_error"


class GitUnavailableError(GitError):
    """No usable git program was found."""

    code = "git_unavailable"


class GitCommandRefusedError(GitError):
    """A git command or option outside the fixed read-only list was requested."""

    code = "git_command_refused"


class GitTimeoutError(GitError):
    """git ran longer than allowed and was stopped."""

    code = "git_timeout"


class GitOutputLimitError(GitError):
    """git printed more than allowed and was stopped."""

    code = "git_output_limit"


class UnknownRefError(GitError):
    """A branch, tag or commit does not exist in the repository."""

    code = "unknown_ref"


class MissingObjectError(GitError):
    """An object the command needs is not in the local repository."""

    code = "missing_object"


class GitParseError(GitError):
    """git's output did not have the expected form. Nothing after the last good commit is used."""

    code = "git_parse_error"


class RangeTooLargeError(GitError):
    """There is no known starting point and the whole history is longer than the limit."""

    code = "range_too_large"


class NotARepositoryError(GitError):
    """The path is not the top folder of a git work tree."""

    code = "not_a_repository"


class UnsafeRepositoryError(GitError):
    """The repository could make ChangePlus read or run something outside itself."""

    code = "unsafe_repository"


class UnsupportedRepositoryError(GitError):
    """The repository uses a format or platform ChangePlus does not support."""

    code = "unsupported_repository"


class RepositoryChangedError(GitError):
    """The repository's structure or config changed while it was being read."""

    code = "repository_changed"


class SetupRequiredError(ChangePlusError):
    """Repository access has not been granted."""

    code = "setup_required"


class CodeAccessRequiredError(ChangePlusError):
    """Reading source code has not been allowed. Metadata access alone is not enough."""

    code = "code_access_required"


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ReportMode(StrEnum):
    """Daily report modes."""

    DISCOVERY = "discovery"
    ACTIVITY = "activity"


class ActivityDateField(StrEnum):
    """Which commit date activity mode uses (``report.activity_date``)."""

    AUTHOR = "author"
    COMMITTER = "committer"


class RunKind(StrEnum):
    DAILY = "daily"
    RELEASE = "release"
    ADHOC = "adhoc"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"
    FILES_MISSING = "files_missing"


class FileStatus(StrEnum):
    """Change status letters as Git reports them (without similarity scores)."""

    ADDED = "A"
    COPIED = "C"
    DELETED = "D"
    MODIFIED = "M"
    RENAMED = "R"
    TYPE_CHANGED = "T"
    UNMERGED = "U"
    UNKNOWN = "X"


class IncompleteReason(StrEnum):
    """Why some evidence for a commit is missing. Reports must show these."""

    SHALLOW_BOUNDARY = "shallow_boundary"  # the clone ends here, so there is nothing to compare
    LINE_COUNTS_MISSING = "line_counts_missing"  # files are known; counts and renames are not
    FILE_LIST_MISSING = "file_list_missing"  # the changed files are not known at all


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

SHA1_HEX_LENGTH = 40
_SHA1_RE = re.compile(r"[0-9a-f]{40}")


def validate_sha(value: object, *, field_name: str = "sha") -> str:
    """Return ``value`` if it is a full lowercase 40-hex SHA-1, else raise.

    The full SHA is the only commit identity. Abbreviated SHAs and
    SHA-256 object names are refused here; SHA-256 repositories get a clear error
    earlier, at repository validation.
    """
    if not isinstance(value, str) or _SHA1_RE.fullmatch(value) is None:
        raise InvalidModelError(
            f"{field_name} must be a full 40-character lowercase hex SHA, got {value!r}"
        )
    return value


def require_utc(value: object, *, field_name: str) -> datetime:
    """Return ``value`` if it is an aware datetime in UTC, else raise."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise InvalidModelError(f"{field_name} must be a timezone-aware UTC datetime")
    return value


def detached_ref_name(sha: str) -> str:
    """Checkpoint key for a detached HEAD: ``HEAD@<sha>``."""
    return f"HEAD@{validate_sha(sha)}"


# ---------------------------------------------------------------------------
# Commits and file changes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GitTimestamp:
    """A date recorded in commit metadata: an unverified claim, not proof of work time.

    ``utc`` is the instant; ``offset_minutes`` is the author's or committer's recorded
    UTC offset, kept as an integer because Git accepts offsets outside +/-24 hours.
    """

    utc: datetime
    offset_minutes: int

    def __post_init__(self) -> None:
        require_utc(self.utc, field_name="utc")
        if isinstance(self.offset_minutes, bool) or not isinstance(self.offset_minutes, int):
            raise InvalidModelError("offset_minutes must be an integer")


@dataclass(frozen=True, slots=True)
class Person:
    """A name and email from commit metadata. Either may be empty."""

    name: str
    email: str

    def is_called(self, who: str) -> bool:
        """Whether ``who`` is this email, or whole words of this name, in any letter case."""
        wanted = who.strip().casefold()
        if not wanted:
            return False
        if wanted == self.email.casefold():
            return True
        return re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", self.name.casefold()) is not None


@dataclass(frozen=True, slots=True)
class Commit:
    """One commit as collected. Identity is the full SHA alone."""

    sha: str
    parents: tuple[str, ...]
    author: Person
    author_date: GitTimestamp
    committer: Person
    committer_date: GitTimestamp
    subject: str
    body: str
    encoding: str | None = None
    message_lossy: bool = False
    incomplete: tuple[IncompleteReason, ...] = ()

    def __post_init__(self) -> None:
        validate_sha(self.sha)
        if not isinstance(self.parents, tuple):
            raise InvalidModelError("parents must be a tuple of SHAs")
        for parent in self.parents:
            validate_sha(parent, field_name="parent")
        if len(set(self.parents)) != len(self.parents):
            raise InvalidModelError(f"commit {self.sha} lists the same parent twice")
        if self.sha in self.parents:
            raise InvalidModelError(f"commit {self.sha} lists itself as a parent")

    @property
    def is_root(self) -> bool:
        return not self.parents

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1

    def activity_date(self, which: ActivityDateField) -> GitTimestamp:
        """The date activity mode filters on (author by default)."""
        if which is ActivityDateField.COMMITTER:
            return self.committer_date
        return self.author_date


@dataclass(frozen=True, slots=True)
class FileChange:
    """One file entry of a commit's diff (against the first parent for merges).

    Paths are bytes, exactly as Git reports them; ``path_display`` is only for
    showing to people. ``insertions``/``deletions`` are ``None`` for binary files, and
    also when ``stats_reliable`` is false because the counts could not be read.
    ``seq`` is the entry's position in Git's output for this commit.
    """

    sha: str
    seq: int
    path_bytes: bytes
    status: FileStatus
    insertions: int | None
    deletions: int | None
    old_path_bytes: bytes | None = None
    stats_reliable: bool = True

    def __post_init__(self) -> None:
        validate_sha(self.sha)
        if self.seq < 0:
            raise InvalidModelError("seq must not be negative")
        if not self.path_bytes:
            raise InvalidModelError("path_bytes must not be empty")
        if (self.insertions is None) != (self.deletions is None):
            raise InvalidModelError("insertions and deletions must both be set or both be None")
        for count in (self.insertions, self.deletions):
            if count is not None and count < 0:
                raise InvalidModelError("line counts must not be negative")
        renamed_or_copied = self.status in (FileStatus.RENAMED, FileStatus.COPIED)
        if renamed_or_copied != (self.old_path_bytes is not None):
            raise InvalidModelError(
                "old_path_bytes is required for, and only for, renames and copies"
            )

    @property
    def is_binary(self) -> bool:
        return self.insertions is None and self.stats_reliable

    @property
    def path_display(self) -> str:
        """A lossless, printable form of the path (invalid UTF-8 shown as ``\\xNN``)."""
        return self.path_bytes.decode("utf-8", errors="backslashreplace")


# ---------------------------------------------------------------------------
# Repositories, checkpoints, runs and collections
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Repository:
    id: int
    root_path: str
    display_name: str
    object_format: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """The last SHA reported for one ref. It moves only on a completed run."""

    repo_id: int
    ref_name: str
    last_sha: str
    run_id: str
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.ref_name:
            raise InvalidModelError("ref_name must not be empty")
        validate_sha(self.last_sha, field_name="last_sha")
        require_utc(self.updated_at, field_name="updated_at")


@dataclass(frozen=True, slots=True)
class NewRun:
    """What is known when a run starts."""

    id: str
    kind: RunKind
    started_at: datetime
    mode: ReportMode | None = None
    report_date: date | None = None
    timezone: str | None = None
    from_sha: str | None = None
    to_sha: str | None = None
    evidence_level: str = "metadata"
    schema_version: str = "1.0"

    def __post_init__(self) -> None:
        if not self.id:
            raise InvalidModelError("run id must not be empty")
        require_utc(self.started_at, field_name="started_at")
        for name in ("from_sha", "to_sha"):
            value = getattr(self, name)
            if value is not None:
                validate_sha(value, field_name=name)


@dataclass(frozen=True, slots=True)
class Run:
    """A stored run, as read back from history."""

    id: str
    repo_id: int
    kind: RunKind
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None
    mode: ReportMode | None
    report_date: date | None
    timezone: str | None
    from_sha: str | None
    to_sha: str | None
    output_dir: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class CollectionWarning:
    """A warning that reports must show, such as rewritten history or clock skew."""

    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True, slots=True)
class Collection:
    """The result of collecting one range of one ref.

    ``commits`` are in topological order (oldest first), never date order.
    """

    repo_root: str
    ref_name: str
    from_sha: str | None
    to_sha: str | None
    commits: tuple[Commit, ...]
    file_changes: tuple[FileChange, ...]
    collected_at: datetime
    warnings: tuple[CollectionWarning, ...] = ()

    def __post_init__(self) -> None:
        if not self.ref_name:
            raise InvalidModelError("ref_name must not be empty")
        require_utc(self.collected_at, field_name="collected_at")
        for name in ("from_sha", "to_sha"):
            value = getattr(self, name)
            if value is not None:
                validate_sha(value, field_name=name)
        shas = [c.sha for c in self.commits]
        if len(set(shas)) != len(shas):
            raise InvalidModelError("a collection must not contain the same commit twice")
        known = set(shas)
        seen_entries: set[tuple[str, int]] = set()
        for change in self.file_changes:
            if change.sha not in known:
                raise InvalidModelError(f"file change refers to unknown commit {change.sha}")
            key = (change.sha, change.seq)
            if key in seen_entries:
                raise InvalidModelError(f"duplicate file change seq {change.seq} for {change.sha}")
            seen_entries.add(key)

    @property
    def is_empty(self) -> bool:
        return not self.commits
