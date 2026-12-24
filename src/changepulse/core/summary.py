"""Summaries of any commits the user chooses: days, a commit range, or the latest few.

Everything is read from the repository at that moment. Nothing is stored, and the daily
checkpoint does not move, so a summary never changes what the next daily report contains.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from changepulse.collectors.collect import COMMIT_BATCH, Collected, collect
from changepulse.collectors.git import GitRepository, open_repository
from changepulse.collectors.ranges import (
    CommitRange,
    Target,
    all_commits,
    between,
    latest_commits,
    read_target,
)
from changepulse.config.paths import Paths
from changepulse.config.settings import Settings
from changepulse.core.daily import skewed_dates, utc_now, zone_warnings
from changepulse.core.dates import resolve_report_zone, start_of_day, system_zone_name
from changepulse.models import CollectionWarning, Commit, ConfigError, ReportMode
from changepulse.reports.snapshot import Selection, Snapshot, repository_name

MAX_LAST = 1000
STANDUP_LOOK_BACK_DAYS = 7


@dataclass(frozen=True, slots=True)
class SummaryRequest:
    """At most one way to choose commits. With none, today's commits are chosen."""

    repository: Path
    since: date | None = None
    until: date | None = None  # included
    from_ref: str | None = None  # not included
    to_ref: str | None = None  # included
    last: int | None = None
    author: str | None = None  # a name, an email, or "me"

    def __post_init__(self) -> None:
        days = self.since is not None or self.until is not None
        commits = self.from_ref is not None or self.to_ref is not None
        if days + commits + (self.last is not None) > 1:
            raise ConfigError("choose days, a commit range, or the last commits, not several")
        if commits and self.from_ref is None:
            raise ConfigError("a commit range needs a starting commit")
        if self.until is not None and self.since is None:
            raise ConfigError("an end date needs a start date")
        if self.since is not None and self.until is not None and self.until < self.since:
            raise ConfigError("the end date is before the start date")
        if self.last is not None and not 1 <= self.last <= MAX_LAST:
            raise ConfigError(f"the number of commits must be between 1 and {MAX_LAST}")


@dataclass(frozen=True, slots=True)
class Standup:
    """``day``'s commits, and those of the last earlier day that has any."""

    day: date
    previous_day: date | None
    author: str | None
    snapshot: Snapshot  # every commit of the days looked at

    def commits(self, day: date | None) -> list[Commit]:
        return [c for c in self.snapshot.commits if commit_day(self.snapshot, c) == day]


def commit_day(snapshot: Snapshot, commit: Commit) -> date:
    return commit.activity_date(snapshot.activity_field).utc.astimezone(snapshot.zone).date()


def resolve_author(author: str | None, settings: Settings) -> str | None:
    if author is None or author.strip().casefold() != "me":
        return author
    if settings.report.author is None:
        raise ConfigError(
            "ChangePulse does not know your name in commits",
            hint='set author = "Your Name" under [report] in config.toml, or give a name',
        )
    return settings.report.author


def summarize(
    request: SummaryRequest, *, paths: Paths, settings: Settings | None = None,
    git: Path | None = None, clock: Callable[[], datetime] = utc_now,
) -> Snapshot:  # fmt: skip
    settings = settings or Settings()
    author = resolve_author(request.author, settings)
    repo = open_repository(request.repository, paths=paths, git=git)
    repo.require_history()
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name())
    now = clock()
    today = now.astimezone(zone.zone).date()
    which = settings.report.activity_date
    target = read_target(repo)
    chosen, end = CommitRange(None, ()), target.tip

    def by_author(commit: Commit) -> bool:
        return author is None or commit.author.is_called(author)

    if request.from_ref is not None:
        start = repo.resolve_ref(request.from_ref)
        end = repo.resolve_ref(request.to_ref or "HEAD")
        chosen = between(repo, start, end)
        found = collect(repo, chosen.shas, by_author)
        to_name = request.to_ref or target.display_name
        selection = Selection(
            f"commits after {request.from_ref}, up to and including {to_name}",
            {"type": "commit_range", "from": request.from_ref, "to": to_name,
             "from_is_included": False},
        )  # fmt: skip
    elif request.last is not None:
        found = _last(repo, target, request.last, by_author, filtered=author is not None)
        selection = Selection(
            f"the last {request.last} commits" if request.last > 1 else "the last commit",
            {"type": "last_commits", "count": request.last},
        )
    else:
        since = request.since or today
        until = request.until or (since if request.since is None else today)
        if until < since:
            raise ConfigError("the start date is in the future")
        try:
            first, after = (start_of_day(d, zone.zone) for d in (since, until + timedelta(days=1)))
        except OverflowError as exc:
            raise ConfigError("the dates are outside the supported range") from exc
        shas = all_commits(repo, target.tip) if target.tip else ()
        found = collect(
            repo, shas, lambda c: first <= c.activity_date(which).utc < after and by_author(c)
        )
        days = since.isoformat() if since == until else f"{since} to {until}"
        selection = Selection(
            f"commits dated {days}",
            {"type": "dates", "since": since.isoformat(), "until": until.isoformat()},
        )
    if author is not None:
        selection = Selection(
            f"{selection.text}, by {author}", {**selection.details, "author": author}
        )
    cut_off = (
        CollectionWarning(
            "shallow_clone", "This is a shallow clone, so older commits are missing from it and "
            "cannot be listed.",
        ),
    ) if repo.layout.shallow else ()  # fmt: skip
    return Snapshot(
        repository=repository_name(repo.layout.root), ref=target.display_name,
        mode=ReportMode.ACTIVITY, day=today, zone=zone.zone, activity_field=which,
        generated_at=now, from_sha=chosen.from_sha, to_sha=end, commits=found.commits,
        file_changes=found.file_changes, labels=target.labels,
        clock_skew=skewed_dates(found.commits, now),
        warnings=(*chosen.warnings, *cut_off, *found.warnings, *zone_warnings(zone)),
        selection=selection,
    )  # fmt: skip


def _last(
    repo: GitRepository, target: Target, count: int, wanted: Callable[[Commit], bool], *,
    filtered: bool,
) -> Collected:  # fmt: skip
    """The newest ``count`` commits that are ``wanted``, oldest first."""
    if target.tip is None:
        return Collected((), (), ())
    if not filtered:
        return collect(repo, latest_commits(repo, target.tip, count)[::-1])
    newest_first = latest_commits(repo, target.tip)
    matching: list[str] = []
    for start in range(0, len(newest_first), COMMIT_BATCH):
        batch = _wanted_shas(repo, newest_first[start : start + COMMIT_BATCH], wanted)
        matching += batch
        if len(matching) >= count:
            break
    return collect(repo, matching[:count][::-1])


def _wanted_shas(
    repo: GitRepository, shas: Sequence[str], wanted: Callable[[Commit], bool]
) -> list[str]:
    kept: list[str] = []

    def note(commit: Commit) -> bool:
        if wanted(commit):
            kept.append(commit.sha)
        return False  # only the metadata is needed here, so no files are read

    collect(repo, shas, note)
    return kept


def standup(
    repository: Path, *, day: date | None = None, author: str | None = None, paths: Paths,
    settings: Settings | None = None, git: Path | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> Standup:  # fmt: skip
    """Commits of ``day`` (today by default) and of the last active day in the week before.

    Without ``author``, the user's configured name is used, or everybody if there is none.
    """
    settings = settings or Settings()
    author = resolve_author(author, settings) or settings.report.author
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name())
    now = clock()
    day = day or now.astimezone(zone.zone).date()
    if day <= date.min + timedelta(days=STANDUP_LOOK_BACK_DAYS + 1):
        raise ConfigError("the date is outside the supported range")
    snapshot = summarize(
        SummaryRequest(repository, since=day - timedelta(days=STANDUP_LOOK_BACK_DAYS), until=day,
                       author=author),
        paths=paths, settings=settings, git=git, clock=lambda: now,
    )  # fmt: skip
    earlier = {commit_day(snapshot, c) for c in snapshot.commits} - {day}
    return Standup(day, max(earlier, default=None), author, snapshot)
