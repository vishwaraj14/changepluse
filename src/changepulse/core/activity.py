"""Commits put together by what connects them, with the reasons. Nothing is stored."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from changepulse.analysis.grouping import Facts, Group, connect, group
from changepulse.analysis.related_tests import Related
from changepulse.collectors.git import open_repository
from changepulse.config.paths import Paths
from changepulse.config.settings import Settings
from changepulse.core.changes import MAX_COMMITS, CommitAnalysis, analyze_commits
from changepulse.core.daily import utc_now
from changepulse.core.related import relate
from changepulse.core.summary import SummaryRequest, summarize
from changepulse.models import RangeTooLargeError
from changepulse.reports.snapshot import Snapshot


@dataclass(frozen=True, slots=True)
class Activity:
    """``commits``, ``facts`` and ``tests`` share one order, oldest first. Groups refer to it."""

    snapshot: Snapshot
    commits: tuple[CommitAnalysis, ...]
    facts: tuple[Facts, ...]
    tests: tuple[Related, ...]
    groups: tuple[Group, ...]

    def alone(self) -> list[int]:
        """Commits without a group, except merges."""
        grouped = {i for g in self.groups for i in g.members}
        return [i for i, f in enumerate(self.facts) if i not in grouped and not f.merge]


def group_activity(
    request: SummaryRequest, *, paths: Paths, settings: Settings | None = None,
    git: Path | None = None, clock: Callable[[], datetime] = utc_now,
) -> Activity:  # fmt: skip
    chosen = summarize(request, paths=paths, settings=settings, git=git, clock=clock)
    if len(chosen.commits) > MAX_COMMITS:
        raise RangeTooLargeError(
            f"{len(chosen.commits)} commits match, and at most {MAX_COMMITS} can be grouped",
            hint="choose fewer days, a later start, or --last",
        )
    repo = open_repository(request.repository, paths=paths, git=git)
    commits, _ = analyze_commits(repo, [c.sha for c in chosen.commits])
    found = relate(repo, commits)
    groups = group(len(commits), connect(found.facts, found.reasons))
    return Activity(chosen, commits, found.facts, found.tests, groups)
