"""Which commits a run covers."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from changeplus.collectors.git import REF_FORMAT, GitRepository
from changeplus.models import (
    CollectionWarning,
    Commit,
    GitParseError,
    MissingObjectError,
    RangeTooLargeError,
    UnknownRefError,
    detached_ref_name,
)

_BRANCH = "refs/heads/"
_TAG = "refs/tags/"


@dataclass(frozen=True, slots=True)
class Target:
    """The checked-out branch, or a detached HEAD, at one fixed commit.

    ``tip`` is ``None`` for a repository without commits. ``labels`` maps a commit to the
    branches and tags that pointed at it when the run started.
    """

    ref_name: str
    tip: str | None
    labels: dict[str, tuple[str, ...]]

    @property
    def display_name(self) -> str:
        return self.ref_name.removeprefix(_BRANCH)


@dataclass(frozen=True, slots=True)
class CommitRange:
    """Commits to report, oldest first in topological order."""

    from_sha: str | None
    shas: tuple[str, ...]
    unreachable: tuple[str, ...] = ()
    warnings: tuple[CollectionWarning, ...] = ()


def _refs(repo: GitRepository) -> list[tuple[str, str]]:
    """``(ref name, commit or tagged object)`` for every local branch and tag."""
    out = repo.run("for-each-ref", f"--format={REF_FORMAT}", "refs/heads", "refs/tags").stdout
    refs = []
    for line in out.splitlines():
        fields = line.decode("utf-8", "replace").split("\0")
        if len(fields) != 4:
            raise GitParseError("cannot read git's list of branches and tags")
        name, sha, _, peeled = fields[3], *fields[:3]
        refs.append((name, peeled or sha))
    return refs


def read_target(repo: GitRepository) -> Target:
    """Fix the commit this run reads up to. Later changes to the branch do not affect it."""
    refs = _refs(repo)
    labels: dict[str, tuple[str, ...]] = {}
    for name, sha in refs:
        label = f"tag: {name.removeprefix(_TAG)}" if name.startswith(_TAG) else name[len(_BRANCH):]
        labels[sha] = (*labels.get(sha, ()), label)
    head = repo.run("symbolic-ref", "-q", "HEAD")
    if head.exit_code != 0:
        tip = repo.resolve_ref("HEAD")
        return Target(detached_ref_name(tip), tip, labels)
    branch = head.stdout.decode("utf-8", "replace").removesuffix("\n")
    try:
        return Target(branch, repo.resolve_ref("HEAD"), labels)
    except UnknownRefError:
        if any(name == branch for name, _ in refs):
            raise  # the branch exists but its commit cannot be read
        return Target(branch, None, labels)


def _list(repo: GitRepository, *args: str) -> tuple[str, ...]:
    out = repo.run("rev-list", "--topo-order", "--reverse", *args).stdout
    return tuple(out.decode("ascii", "replace").split())


def branches(repo: GitRepository) -> dict[str, str]:
    """Every local branch and its newest commit."""
    return {name: sha for name, sha in _refs(repo) if name.startswith(_BRANCH)}


def parents_of_all(repo: GitRepository, tip: str) -> dict[str, tuple[str, ...]]:
    """Every commit up to ``tip`` with its parents. None at the cut of a shallow clone."""
    lines = repo.run("rev-list", "--parents", tip).stdout.decode("ascii", "replace").splitlines()
    return {sha: tuple(parents) for sha, *parents in map(str.split, lines)}


def count_between(repo: GitRepository, start: str, end: str) -> int | None:
    """How many commits ``end`` has that ``start`` does not. ``None`` if ``start`` is not in it."""
    if not _exists(repo, start):
        return None
    if repo.run("merge-base", "--is-ancestor", start, end).exit_code != 0:
        return None
    return int(repo.run("rev-list", "--count", f"^{start}", end).stdout)


def all_commits(repo: GitRepository, tip: str) -> tuple[str, ...]:
    return _list(repo, tip)


def latest_commits(repo: GitRepository, tip: str, count: int | None = None) -> tuple[str, ...]:
    """Newest first, in the order of a plain ``git log``."""
    limit = () if count is None else (f"--max-count={count}",)
    out = repo.run("rev-list", *limit, tip).stdout
    return tuple(out.decode("ascii", "replace").split())


def between(repo: GitRepository, start: str, end: str) -> CommitRange:
    """The commits of ``end`` that ``start`` does not have, like ``git log start..end``."""
    shas = _list(repo, f"^{start}", end)
    if repo.run("merge-base", "--is-ancestor", start, end).exit_code == 0:
        return CommitRange(start, shas)
    only_start = _list(repo, f"^{end}", start)
    message = (
        "The starting commit is newer than the ending commit, so nothing is listed. Swap them."
        if not shas
        else "The starting commit is not part of the ending commit's history, because they are "
        "on different branches or the history was rewritten. Only commits that the ending "
        f"commit has and the start does not are listed; {len(only_start)} exist only at the start."
    )
    return CommitRange(
        start, shas, warnings=(CollectionWarning("range_not_linear", message),)
    )


def brought_in(repo: GitRepository, merge: Commit) -> tuple[str, ...]:
    """The commits that a merge added to its first parent. Nothing in a shallow clone, where the
    answer would be wrong."""
    if repo.layout.shallow or not merge.is_merge:
        return ()
    return _list(repo, f"^{merge.parents[0]}", *merge.parents[1:])


def _exists(repo: GitRepository, sha: str) -> bool:
    try:
        out = repo.run("cat-file", "--batch-check", shas=[sha]).stdout
    except MissingObjectError:
        return False
    return out.split(b" ")[1:2] == [b"commit"]


def _whole_history(
    repo: GitRepository, tip: str, reported: AbstractSet[str], limit: int
) -> tuple[str | None, tuple[str, ...]]:
    """Everything up to ``tip``, starting after the newest commit already reported."""
    listed = _list(repo, f"--max-count={limit + 1}", tip)
    known = next((sha for sha in reversed(listed) if sha in reported), None)
    if known is not None:
        return known, _list(repo, f"^{known}", tip)
    if len(listed) > limit:
        raise RangeTooLargeError(
            f"there is no earlier report to start from and the history has more than {limit} "
            "commits",
            hint="give a starting commit, branch or tag",
        )
    return None, listed


def new_commits(
    repo: GitRepository, tip: str, checkpoint: str | None, reported: AbstractSet[str], *,
    limit: int, since: str | None = None,
) -> CommitRange:  # fmt: skip
    """Commits reachable from ``tip`` that no earlier report for this ref has covered."""

    def fresh(shas: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sha for sha in shas if sha not in reported)

    if since is not None:
        return CommitRange(since, fresh(_list(repo, f"^{since}", tip)))
    if checkpoint is None:
        start, shas = _whole_history(repo, tip, reported, limit)
        return CommitRange(start, fresh(shas))
    if not _exists(repo, checkpoint):
        start, shas = _whole_history(repo, tip, reported, limit)
        warning = CollectionWarning(
            "history_rewritten",
            "The last reported commit no longer exists in this repository. The history was "
            "rewritten, or this is a different or shallower clone.",
            {"last_reported": checkpoint},
        )
        return CommitRange(start, fresh(shas), warnings=(warning,))
    if repo.run("merge-base", "--is-ancestor", checkpoint, tip).exit_code == 0:
        return CommitRange(checkpoint, fresh(_list(repo, f"^{checkpoint}", tip)))

    base = repo.run("merge-base", checkpoint, tip)
    start = base.stdout.decode("ascii", "replace").strip() if base.exit_code == 0 else None
    if start is None:
        start, shas = _whole_history(repo, tip, reported, limit)
    else:
        shas = _list(repo, f"^{start}", tip)
    # In a shallow clone, "not an ancestor" may only mean that the link was cut off.
    gone = () if repo.layout.shallow else tuple(
        sha for sha in _list(repo, f"^{tip}", checkpoint) if sha in reported
    )  # fmt: skip
    warning = CollectionWarning(
        "history_rewritten",
        "The branch no longer contains the last reported commit (force-push, rebase or reset). "
        "Some commits below may be new versions of commits already reported.",
        {"last_reported": checkpoint, "no_longer_on_branch": list(gone)},
    )
    return CommitRange(start, fresh(shas), gone, (warning,))
