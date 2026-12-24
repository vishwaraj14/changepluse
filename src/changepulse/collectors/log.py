"""Commit metadata: the parser for ``git log`` output."""

from __future__ import annotations

from collections.abc import Sequence

from changepulse.collectors.git import LOG_FORMAT, GitRepository
from changepulse.core.dates import parse_git_timestamp
from changepulse.models import (
    Commit,
    DateError,
    GitOutputLimitError,
    GitParseError,
    InvalidModelError,
    Person,
)

LOG_OPTIONS = ("--no-walk=unsorted", "--stdin", "-z", "--no-mailmap", "--no-color",
               f"--format={LOG_FORMAT}")  # fmt: skip
_FIELDS = 11


def parse_log(output: bytes, expected: Sequence[str]) -> list[Commit]:
    """Parse one batch. Every record must be the next expected commit, or parsing stops."""
    fields = output.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    commits: list[Commit] = []
    for index, sha in enumerate(expected):
        record = fields[index * _FIELDS : (index + 1) * _FIELDS]
        if len(record) != _FIELDS or record[0] != sha.encode("ascii"):
            raise _problem("the commit list does not line up", commits)
        try:
            commits.append(_commit(sha, record))
        except (DateError, InvalidModelError) as exc:
            raise _problem(f"commit {sha} has invalid metadata", commits) from exc
    if len(fields) != len(expected) * _FIELDS:
        raise _problem("there is unexpected extra data", commits)
    return commits


def _problem(what: str, good: Sequence[Commit]) -> GitParseError:
    last = f"the last good commit is {good[-1].sha}" if good else "no commit was read"
    return GitParseError(f"cannot read git's commit data: {what}; {last}")


def _commit(sha: str, record: Sequence[bytes]) -> Commit:
    texts = [field.decode("utf-8", "replace") for field in record]
    _, parents, name, email, date, c_name, c_email, c_date, encoding, subject, body = texts
    return Commit(
        sha=sha,
        parents=tuple(parents.split()),
        author=Person(name, email),
        author_date=parse_git_timestamp(date),
        committer=Person(c_name, c_email),
        committer_date=parse_git_timestamp(c_date),
        subject=subject,
        body=body,
        encoding=encoding or None,
        message_lossy=any(t.encode("utf-8") != raw for t, raw in zip(texts, record, strict=True)),
    )


def read_commits(repo: GitRepository, shas: Sequence[str]) -> list[Commit]:
    """Metadata for one batch, halving it if the messages are too large to read together."""
    try:
        output = repo.run("log", *LOG_OPTIONS, shas=shas).stdout
    except GitOutputLimitError:
        if len(shas) <= 1:
            raise
        middle = len(shas) // 2
        return read_commits(repo, shas[:middle]) + read_commits(repo, shas[middle:])
    return parse_log(output, shas)


def true_parents(repo: GitRepository, sha: str) -> tuple[str, ...]:
    """Parents recorded in the commit itself.

    At a shallow boundary git reports no parents, which would make the commit look like
    the start of the project.
    """
    raw = repo.run("cat-file", "commit", sha).stdout
    header = raw.split(b"\n\n", 1)[0].split(b"\n")
    return tuple(
        line.removeprefix(b"parent ").decode("ascii", "replace")
        for line in header
        if line.startswith(b"parent ")
    )
