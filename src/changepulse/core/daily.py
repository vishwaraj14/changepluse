"""One daily run, from opening the repository to moving the checkpoint."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from changepulse.collectors.collect import Collected, collect
from changepulse.collectors.git import GitRepository, open_repository
from changepulse.collectors.ranges import (
    CommitRange,
    Target,
    all_commits,
    new_commits,
    read_target,
)
from changepulse.config.paths import Paths, repo_key, repo_reports_dir
from changepulse.config.settings import Settings
from changepulse.core.dates import (
    ResolvedZone,
    day_window,
    detect_clock_skew,
    find_late_arrivals,
    resolve_report_zone,
    system_zone_name,
)
from changepulse.models import (
    ChangePulseError,
    CollectionWarning,
    Commit,
    ConfigError,
    NewRun,
    PersistError,
    ReportMode,
    RunKind,
)
from changepulse.reports.persist import (
    prepare_folder,
    recover,
    repository_lock,
    write_latest,
    write_report,
)
from changepulse.reports.snapshot import Snapshot, render, repository_name
from changepulse.storage import CompleteStats, RunResult, Store, open_store


@dataclass(frozen=True, slots=True)
class DailyRequest:
    """What to report. ``day`` is for activity mode, ``since`` for discovery mode."""

    repository: Path
    mode: ReportMode = ReportMode.DISCOVERY
    day: date | None = None
    since: str | None = None
    no_history: bool = False


@dataclass(frozen=True, slots=True)
class DailyResult:
    run_id: str
    folder: Path
    snapshot: Snapshot
    stats: CompleteStats


def utc_now() -> datetime:
    return datetime.now(UTC)


def skewed_dates(commits: tuple[Commit, ...], now: datetime) -> dict[str, tuple[str, ...]]:
    """The commits whose dates look inconsistent, and why."""
    known = {c.sha: c for c in commits}
    return {
        c.sha: tuple(flag.value for flag in flags)
        for c in commits
        if (flags := detect_clock_skew(c, known, now))
    }


def zone_warnings(zone: ResolvedZone) -> tuple[CollectionWarning, ...]:
    if zone.warning is None:
        return ()
    return (CollectionWarning("timezone_unknown", f"{zone.warning}."),)


def run_daily(
    request: DailyRequest, *, paths: Paths, settings: Settings | None = None,
    git: Path | None = None, clock: Callable[[], datetime] = utc_now,
) -> DailyResult:  # fmt: skip
    """Collect, write the report, then record it and move the checkpoint, in that order."""
    settings = settings or Settings()
    if request.mode is ReportMode.DISCOVERY and request.day is not None:
        raise ConfigError("a date can only be chosen in activity mode")
    if request.mode is ReportMode.ACTIVITY and request.since is not None:
        raise ConfigError("a starting commit can only be chosen in discovery mode")
    repo = open_repository(request.repository, paths=paths, git=git)
    repo.require_history()
    # Text that SQLite and JSON can hold, even if the path is not valid UTF-8.
    root = os.fsencode(repo.layout.root).decode("utf-8", "backslashreplace")
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name())
    with repository_lock(paths, repo_key(root)):
        folder = repo_reports_dir(paths, repository_name(Path(root)), root)
        prepare_folder(paths, folder)
        store = open_store(settings.storage, paths, no_history=request.no_history)
        try:
            run = _Run(
                request=request, settings=settings, repo=repo, store=store, zone=zone,
                folder=folder, root=root, clock=clock,
            )  # fmt: skip
            return run.execute()
        finally:
            store.close()


class _Run:
    def __init__(
        self, *, request: DailyRequest, settings: Settings, repo: GitRepository, store: Store,
        zone: ResolvedZone, folder: Path, root: str, clock: Callable[[], datetime],
    ) -> None:  # fmt: skip
        self.request, self.settings, self.repo, self.store = request, settings, repo, store
        self.zone, self.folder, self.clock = zone, folder, clock
        self.started = clock()
        self.run_id = f"{self.started:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
        self.name = repository_name(Path(root))
        self.repo_id = store.ensure_repository(root, self.name, "sha1", self.started)
        self.day = request.day or self.started.astimezone(zone.zone).date()

    def execute(self) -> DailyResult:
        recover(self.store, self.repo_id, self.folder, self.started)
        target = read_target(self.repo)
        previous_at, commits = self._choose(target)
        self.store.begin_run(self.repo_id, NewRun(
            id=self.run_id, kind=RunKind.DAILY, started_at=self.started, mode=self.request.mode,
            report_date=self.day, timezone=self.zone.name, from_sha=commits.from_sha,
            to_sha=target.tip,
        ))  # fmt: skip
        try:
            return self._report(target, previous_at, commits)
        except BaseException as exc:
            message = exc.message if isinstance(exc, ChangePulseError) else type(exc).__name__
            try:
                self.store.fail_run(self.run_id, message, self.clock())
            except ChangePulseError as second:
                exc.add_note(f"the failed run could not be recorded: {second.message}")
            raise

    def _choose(self, target: Target) -> tuple[datetime | None, CommitRange]:
        if target.tip is None:
            return None, CommitRange(None, ())
        if self.request.mode is ReportMode.ACTIVITY:
            return None, CommitRange(None, all_commits(self.repo, target.tip))
        checkpoint = self.store.get_checkpoint(self.repo_id, target.ref_name)
        since = self.request.since
        if since is not None and checkpoint is not None:
            raise ConfigError(
                "a starting commit can only be chosen for the first report of a branch",
                hint="later reports continue from the previous one, so that nothing is skipped",
            )
        commits = new_commits(
            self.repo, target.tip, checkpoint.last_sha if checkpoint else None,
            self.store.reported_shas(self.repo_id, target.ref_name),
            limit=self.settings.collect.rewrite_walk_limit,
            since=self.repo.resolve_ref(since) if since is not None else None,
        )  # fmt: skip
        return checkpoint.updated_at if checkpoint else None, commits

    def _collect(self, commits: CommitRange) -> Collected:
        if self.request.mode is ReportMode.DISCOVERY:
            return collect(self.repo, commits.shas)
        window, which = day_window(self.day, self.zone.zone), self.settings.report.activity_date
        return collect(
            self.repo, commits.shas, lambda c: window.contains(c.activity_date(which).utc)
        )

    def _report(
        self, target: Target, previous_at: datetime | None, commits: CommitRange
    ) -> DailyResult:
        discovery = self.request.mode is ReportMode.DISCOVERY
        which = self.settings.report.activity_date
        found = self._collect(commits)
        collected_at = self.clock()
        skew = skewed_dates(found.commits, collected_at)
        snapshot = Snapshot(
            repository=self.name, ref=target.display_name, mode=self.request.mode, day=self.day,
            zone=self.zone.zone, activity_field=which, generated_at=self.started,
            from_sha=commits.from_sha, to_sha=target.tip, commits=found.commits,
            file_changes=found.file_changes,
            late=frozenset(c.sha for c in find_late_arrivals(found.commits, previous_at, which)),
            labels=target.labels, clock_skew=skew,
            warnings=(*commits.warnings, *found.warnings, *zone_warnings(self.zone)),
        )  # fmt: skip
        output = write_report(self.folder, self.run_id, render(snapshot))
        # The report is safely on disk. Only now may the checkpoint move.
        stats = self.store.complete_run(self.run_id, RunResult(
            repo_id=self.repo_id, ref_name=target.ref_name, commits=found.commits,
            file_changes=found.file_changes,
            reported_shas=tuple(c.sha for c in found.commits) if discovery else (),
            checkpoint_sha=target.tip if discovery else None, output_dir=str(output),
            clock_skew=skew, unreachable_shas=commits.unreachable, warnings=snapshot.warnings,
            collected_at=collected_at,
        ), self.clock())  # fmt: skip
        with suppress(PersistError):  # a convenience; the next run rebuilds it
            write_latest(self.folder, self.run_id)
        return DailyResult(self.run_id, output, snapshot, stats)
