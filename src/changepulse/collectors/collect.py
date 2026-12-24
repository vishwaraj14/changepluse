"""Reading a list of commits in bounded batches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from changepulse.collectors.files import read_changes
from changepulse.collectors.git import GitRepository
from changepulse.collectors.log import read_commits, true_parents
from changepulse.models import CollectionWarning, Commit, FileChange, IncompleteReason
from changepulse.security.paths import shallow_boundaries
from changepulse.security.redact import redact

COMMIT_BATCH = 500
FILE_BATCH = 100

_MESSAGES = {
    IncompleteReason.SHALLOW_BOUNDARY: (
        "This is a shallow clone and its history is cut off here, so the changed files of "
        "these commits are unknown. ChangePulse does not fetch the rest; "
        "`git fetch --unshallow` would."
    ),
    IncompleteReason.LINE_COUNTS_MISSING: (
        "File contents needed for these commits are not in this clone, or were too slow or "
        "large to compare. The changed files are listed, but line counts are unknown and a "
        "rename appears as a deletion and an addition."
    ),
    IncompleteReason.FILE_LIST_MISSING: (
        "The folder listings of these commits are not in this clone, so their changed files "
        "are unknown."
    ),
}


@dataclass(frozen=True, slots=True)
class Collected:
    commits: tuple[Commit, ...]
    file_changes: tuple[FileChange, ...]
    warnings: tuple[CollectionWarning, ...]


def _without_secrets(commit: Commit) -> tuple[Commit, int]:
    subject, body = redact(commit.subject), redact(commit.body)
    if not subject.count and not body.count:
        return commit, 0
    return replace(commit, subject=subject.text, body=body.text), max(subject.count, body.count)


def _warning(code: str, message: str, shas: Sequence[str]) -> CollectionWarning:
    return CollectionWarning(code, message, {"commits": list(shas)})


def collect(
    repo: GitRepository, shas: Sequence[str], keep: Callable[[Commit], bool] | None = None
) -> Collected:
    """Read ``shas`` in order. ``keep`` drops commits before their files are read."""
    boundaries = shallow_boundaries(repo.layout) if repo.layout.shallow else frozenset()
    commits: list[Commit] = []
    redacted: list[str] = []
    for start in range(0, len(shas), COMMIT_BATCH):
        for commit in read_commits(repo, shas[start : start + COMMIT_BATCH]):
            if keep is not None and not keep(commit):
                continue
            clean, secrets = _without_secrets(commit)
            if commit.sha in boundaries:
                clean = replace(clean, parents=true_parents(repo, commit.sha))
            if secrets:
                redacted.append(commit.sha)
            commits.append(clean)

    changes: list[FileChange] = []
    reasons: dict[IncompleteReason, list[str]] = {}
    complained: list[str] = []
    for start in range(0, len(commits), FILE_BATCH):
        batch = commits[start : start + FILE_BATCH]
        evidence = read_changes(repo, batch, boundaries)
        for offset, commit in enumerate(batch):
            changes.extend(evidence.changes[commit.sha])
            reason = evidence.incomplete.get(commit.sha)
            if reason is not None:
                reasons.setdefault(reason, []).append(commit.sha)
                commits[start + offset] = replace(commit, incomplete=(reason,))
        complained += [c.sha for c in batch if c.sha in evidence.git_complained]

    warnings = [
        _warning(reason.value, _MESSAGES[reason], reasons[reason])
        for reason in IncompleteReason
        if reason in reasons
    ]
    if complained:
        warnings.append(_warning(
            "git_warning", "git printed a warning while comparing files. It may have skipped "
            "rename detection or other details for one of these commits.", complained,
        ))  # fmt: skip
    if redacted:
        warnings.append(_warning(
            "secrets_redacted", "Text that looks like a secret was removed from these commit "
            "messages. The secret is still in the repository's history.", redacted,
        ))  # fmt: skip
    lossy = [c.sha for c in commits if c.message_lossy]
    if lossy:
        warnings.append(_warning(
            "text_not_utf8", "Some text in these commits is not valid UTF-8; the unreadable "
            "characters were replaced.", lossy,
        ))  # fmt: skip
    if repo.layout.has_grafts:
        warnings.append(CollectionWarning(
            "grafts_ignored", "The repository has a graft file that changes how history looks. "
            "ChangePulse ignored it and read the real history.",
        ))  # fmt: skip
    return Collected(tuple(commits), tuple(changes), tuple(warnings))
