"""Reading what earlier daily runs stored: reports, and commits to search."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from changepulse.collectors.git import open_repository
from changepulse.config.paths import Paths
from changepulse.config.settings import Settings, StorageMode
from changepulse.core.dates import resolve_report_zone, start_of_day, system_zone_name
from changepulse.core.summary import resolve_author
from changepulse.models import (
    ConfigError,
    HistoryUnavailableError,
    PersistError,
    ReportNotFoundError,
    Run,
    RunKind,
    RunStatus,
)
from changepulse.reports.persist import read_report_file
from changepulse.storage import CommitQuery, FoundCommit, Store, open_store

_MAKE_ONE = "run changepulse daily in the repository first"


@dataclass(frozen=True, slots=True)
class StoredReport:
    run: Run
    folder: Path
    data: dict[str, Any]

    def markdown(self) -> str:
        return read_report_file(self.folder, "report.md").decode("utf-8")

    @property
    def commit_count(self) -> int:
        return int(self.data["totals"]["commits"])


@dataclass(frozen=True, slots=True)
class SearchResult:
    repository: str
    stored_commits: int
    found: tuple[FoundCommit, ...]


@contextmanager
def _history(
    repository: Path, paths: Paths, settings: Settings, git: Path | None
) -> Iterator[tuple[Store, int, Path]]:
    """The store and this repository's number in it. Needs access, like reading git does."""
    repo = open_repository(repository, paths=paths, git=git)
    repo.require_history()
    if settings.storage is StorageMode.NONE:
        raise HistoryUnavailableError(
            "stored reports and search need local history, which is turned off",
            hint='set storage = "sqlite" in config.toml',
        )
    if not os.path.lexists(paths.database_file):
        raise ReportNotFoundError("nothing is stored for this repository yet", hint=_MAKE_ONE)
    store = open_store(settings.storage, paths)
    try:
        root = os.fsencode(repo.layout.root).decode("utf-8", "backslashreplace")
        repo_id = store.find_repository(root)
        if repo_id is None:
            raise ReportNotFoundError("nothing is stored for this repository yet", hint=_MAKE_ONE)
        yield store, repo_id, repo.layout.root
    finally:
        store.close()


def _load(run: Run) -> StoredReport:
    if run.output_dir is None:
        raise PersistError("the stored report has no folder")
    folder = Path(run.output_dir)
    return StoredReport(run, folder, json.loads(read_report_file(folder, "report.json")))


def list_reports(
    repository: Path, *, paths: Paths, settings: Settings, git: Path | None = None
) -> list[Run]:
    """Finished daily reports, oldest first."""
    with _history(repository, paths, settings, git) as (store, repo_id, _):
        return [r for r in store.runs_with_status(repo_id, RunStatus.COMPLETE)
                if r.kind is RunKind.DAILY]  # fmt: skip


def reports_of_day(
    repository: Path, day: date | None = None, *, paths: Paths, settings: Settings,
    git: Path | None = None,
) -> list[StoredReport]:  # fmt: skip
    """The reports of one day (by default the newest day with changes), without empty ones.

    Several runs on one day each hold only what was new, so all of them are returned. If
    every report is empty, the newest is.
    """
    runs = list_reports(repository, paths=paths, settings=settings, git=git)
    if day is not None:
        runs = [r for r in runs if r.report_date == day]
    if not runs:
        when = f" dated {day}" if day else ""
        raise ReportNotFoundError(f"there is no stored daily report{when}", hint=_MAKE_ONE)
    found: list[StoredReport] = []
    for run in reversed(runs):
        if found and found[0].run.report_date != run.report_date:
            break
        report = _load(run)
        if report.commit_count:
            found.insert(0, report)
    return found or [_load(runs[-1])]


def report_by_id(
    repository: Path, run_id: str, *, paths: Paths, settings: Settings, git: Path | None = None
) -> StoredReport:
    runs = list_reports(repository, paths=paths, settings=settings, git=git)
    for run in runs:
        if run.id == run_id:
            return _load(run)
    raise ReportNotFoundError(
        "this repository has no stored report with that ID", hint="changepulse report --list"
    )


def search(
    repository: Path, text: str, *, author: str | None = None, since: date | None = None,
    until: date | None = None, limit: int = 20, paths: Paths, settings: Settings,
    git: Path | None = None,
) -> SearchResult:  # fmt: skip
    """Search the messages and paths of commits that daily runs stored."""
    if not text.strip():
        raise ConfigError("the search text is empty")
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name()).zone
    query = CommitQuery(
        text.strip(), resolve_author(author, settings),
        start_of_day(since, zone) if since else None,
        start_of_day(until + timedelta(days=1), zone) if until else None, limit,
    )  # fmt: skip
    with _history(repository, paths, settings, git) as (store, repo_id, root):
        found = store.search_commits(repo_id, query)
        return SearchResult(root.name, store.count_commits(repo_id), tuple(found))
