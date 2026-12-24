"""Summaries, standups, stored reports and search, checked against git itself."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from changepulse.config.settings import ReportSettings, Settings, StorageMode
from changepulse.core.daily import DailyRequest, run_daily
from changepulse.core.history import SearchResult, report_by_id, reports_of_day, search
from changepulse.core.summary import Standup, SummaryRequest, standup, summarize
from changepulse.models import (
    ConfigError,
    HistoryUnavailableError,
    PersistError,
    ReportNotFoundError,
    SetupRequiredError,
    UnknownRefError,
)
from changepulse.reports.activity import search_markdown, standup_markdown
from changepulse.reports.snapshot import Snapshot, render_markdown
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, allow

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # a Monday
SETTINGS = Settings(report=ReportSettings(timezone="Asia/Kolkata"))
BEN = {"GIT_AUTHOR_NAME": "Ben Li", "GIT_AUTHOR_EMAIL": "ben@example.invalid"}


def summary(lab: Lab, repo: Path, settings: Settings = SETTINGS, **choice: Any) -> Snapshot:
    allow(lab.paths, repo)
    request = SummaryRequest(repo, **choice)
    return summarize(request, paths=lab.paths, settings=settings, git=lab.git_path,
                     clock=lambda: NOW)  # fmt: skip


def shas(result: Snapshot) -> list[str]:
    return [c.sha for c in result.commits]


def daily(lab: Lab, repo: Path, at: datetime = NOW) -> str:
    allow(lab.paths, repo)
    return run_daily(DailyRequest(repo), paths=lab.paths, settings=SETTINGS, git=lab.git_path,
                     clock=lambda: at).run_id  # fmt: skip


# -- choosing commits ---------------------------------------------------------


def test_days_follow_the_reporting_timezone(lab: Lab) -> None:
    repo = lab.repo()
    # Midnight on 7 December in India is 18:30 UTC the day before.
    sunday = commit(lab, repo, "sunday", GIT_AUTHOR_DATE="2026-12-06T18:29:59Z")
    monday = commit(lab, repo, "monday", GIT_AUTHOR_DATE="2026-12-06T18:30:00Z")
    assert shas(summary(lab, repo)) == [monday]
    assert shas(summary(lab, repo, since=date(2026, 12, 6), until=date(2026, 12, 6))) == [sunday]
    assert shas(summary(lab, repo, since=date(2026, 12, 6))) == [sunday, monday]
    text = render_markdown(summary(lab, repo, since=date(2026, 12, 6), until=date(2026, 12, 6)))
    assert "\nmain · commits dated 2026-12-06\n" in text.decode()
    everything = summary(lab, repo, since=date(2026, 12, 1), until=date(2026, 12, 7))
    assert shas(everything) == lab.shas(repo)[::-1]


def test_commit_range_matches_git(lab: Lab) -> None:
    repo = lab.repo()
    start = lab.shas(repo)[1]
    lab.plain(repo, "tag", "v1")
    lab.plain(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    commit(lab, repo, "on side", GIT_AUTHOR_DATE="2020-01-01T00:00:00Z")
    lab.plain(repo, "checkout", "-q", "main")
    commit(lab, repo, "on main")
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    for low, high in ((start, "HEAD"), ("v1", "main"), ("v1", None)):
        expected = lab.plain(repo, "rev-list", f"{low}..{high or 'HEAD'}").stdout.decode().split()
        result = summary(lab, repo, from_ref=low, to_ref=high)
        assert set(shas(result)) == set(expected)
        assert lab.plain(repo, "rev-parse", low).stdout.decode().strip() == result.from_sha
        assert not result.warnings


def test_range_that_is_not_a_straight_line_says_so(lab: Lab) -> None:
    repo = lab.repo()
    swapped = summary(lab, repo, from_ref="HEAD", to_ref="HEAD~1")
    assert not swapped.commits
    assert "Swap them" in swapped.warnings[0].message
    lab.plain(repo, "tag", "old")
    lab.plain(repo, "commit", "-q", "--amend", "-m", "rewritten")
    rewritten = summary(lab, repo, from_ref="old")
    assert shas(rewritten) == [lab.shas(repo)[0]]
    assert "1 exist only at the start" in rewritten.warnings[0].message


@pytest.mark.parametrize("ref", ["missing", "--all", "HEAD:file", "a..b", ""])
def test_bad_refs_are_refused(lab: Lab, ref: str) -> None:
    with pytest.raises(UnknownRefError):
        summary(lab, lab.repo(), from_ref=ref)


def test_last_commits_match_git_log(lab: Lab) -> None:
    repo = lab.repo()
    for number in range(4):
        commit(lab, repo, f"c{number}", **(BEN if number % 2 else {}))
    for count in (1, 2, 5, 100):
        expected = lab.plain(repo, "log", f"-{count}", "--format=%H").stdout.decode().split()
        assert shas(summary(lab, repo, last=count)) == expected[::-1]
    bens = lab.plain(repo, "log", "-1", "--author=Ben", "--format=%H").stdout.decode().split()
    assert shas(summary(lab, repo, last=1, author="ben")) == bens


def test_author_is_a_whole_name_or_email(lab: Lab) -> None:
    repo = lab.repo()
    old = lab.shas(repo)[::-1]
    ben = commit(lab, repo, "by ben", **BEN)
    every: dict[str, Any] = {"since": date(2026, 12, 1)}
    for who in ("ben", "Ben Li", "BEN@example.invalid"):
        assert shas(summary(lab, repo, author=who, **every)) == [ben]
    assert shas(summary(lab, repo, author="be", **every)) == []
    assert shas(summary(lab, repo, author="Ada", **every)) == old
    with pytest.raises(ConfigError):
        summary(lab, repo, author="me", **every)
    mine = replace(SETTINGS, report=replace(SETTINGS.report, author="Ben Li"))
    assert shas(summary(lab, repo, mine, author="me", **every)) == [ben]


@pytest.mark.parametrize(
    "choice",
    [{"last": 0}, {"last": 1, "from_ref": "HEAD"}, {"to_ref": "HEAD"}, {"until": date(2026, 1, 1)},
     {"since": date(2026, 1, 2), "until": date(2026, 1, 1)}, {"since": date(2030, 1, 1)},
     {"since": date.min}, {"since": date(2026, 1, 1), "until": date.max}],
)  # fmt: skip
def test_impossible_choices_are_refused(lab: Lab, choice: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        summary(lab, lab.repo(), **choice)


def test_summary_needs_access_and_changes_nothing(
    lab: Lab, snapshot: Callable[[Path], object]
) -> None:
    repo = lab.repo()
    with pytest.raises(SetupRequiredError):
        summarize(SummaryRequest(repo), paths=lab.paths, git=lab.git_path)
    before = snapshot(repo)
    summary(lab, repo, last=3)
    assert snapshot(repo) == before
    assert not lab.paths.database_file.exists()
    assert not lab.paths.reports_dir.exists()


def test_summary_does_not_affect_the_next_daily_report(lab: Lab) -> None:
    repo = lab.repo()
    daily(lab, repo)
    new = commit(lab, repo, "new", GIT_AUTHOR_DATE="2026-12-07T08:00:00Z")
    assert shas(summary(lab, repo)) == [new]
    run_id = daily(lab, repo)
    stored = report_by_id(repo, run_id, paths=lab.paths, settings=SETTINGS, git=lab.git_path)
    assert [c["sha"] for c in stored.data["commits"]] == [new]


def test_empty_and_shallow_repositories(lab: Lab) -> None:
    empty = lab.tmp / "empty"
    lab.plain(lab.tmp, "init", "-q", str(empty))
    choices: tuple[dict[str, Any], ...] = ({}, {"last": 5})
    for choice in choices:
        assert "no commits yet" in render_markdown(summary(lab, empty, **choice)).decode()
    source = lab.repo()
    clone = lab.tmp / "shallow"
    lab.plain(lab.tmp, "clone", "-q", "--depth", "1", f"file://{source}", str(clone))
    codes = {w.code for w in summary(lab, clone, last=5).warnings}
    assert codes == {"shallow_clone", "shallow_boundary"}


def test_missing_objects_are_reported(lab: Lab) -> None:
    repo = lab.repo()
    (repo / "gone.txt").write_text("text\n")
    sha = commit(lab, repo, "add gone")
    blob = lab.plain(repo, "rev-parse", "HEAD:gone.txt").stdout.decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    result = summary(lab, repo, last=1)
    assert shas(result) == [sha]
    assert result.warnings[0].code == "line_counts_missing"
    assert "at least" in render_markdown(result).decode()


# -- standup ------------------------------------------------------------------


def make_standup(lab: Lab, repo: Path, **options: object) -> Standup:
    allow(lab.paths, repo)
    return standup(repo, paths=lab.paths, settings=SETTINGS, git=lab.git_path,
                   clock=lambda: NOW, **options)  # type: ignore[arg-type]  # fmt: skip


def test_standup_skips_the_weekend(lab: Lab) -> None:
    repo = lab.repo()
    friday = commit(lab, repo, "friday *work*", GIT_AUTHOR_DATE="2026-12-04T08:00:00Z")
    monday = commit(lab, repo, "monday work", GIT_AUTHOR_DATE="2026-12-07T05:00:00Z")
    result = make_standup(lab, repo)
    assert result.previous_day == date(2026, 12, 4)
    assert [c.sha for c in result.commits(result.previous_day)] == [friday]
    assert [c.sha for c in result.commits(result.day)] == [monday]
    text = standup_markdown(result)
    assert text.index("Friday, 2026-12-04") < text.index(r"friday \*work\*") < text.index(
        "## Monday, 2026-12-07") < text.index("monday work") < text.index("Blockers")  # fmt: skip
    assert "Git does not record blockers" in text


def test_standup_without_commits(lab: Lab) -> None:
    repo = lab.repo()
    quiet = make_standup(lab, repo, day=date(2026, 12, 25))
    assert quiet.previous_day is None
    text = standup_markdown(quiet)
    assert "No commits yet." in text
    assert "No commits in the 7 days before." in text
    assert not make_standup(lab, repo, author="Nobody").snapshot.commits


# -- stored reports and search ------------------------------------------------


def test_all_reports_with_changes_of_a_day_are_returned(lab: Lab) -> None:
    repo = lab.repo()

    def stored(day: date | None = None) -> list[str]:
        reports = reports_of_day(repo, day, paths=lab.paths, settings=SETTINGS, git=lab.git_path)
        return [r.run.id for r in reports]

    allow(lab.paths, repo)
    with pytest.raises(ReportNotFoundError):
        stored()
    first = daily(lab, repo)
    commit(lab, repo, "more")
    second = daily(lab, repo, NOW + timedelta(hours=1))
    daily(lab, repo, NOW + timedelta(hours=2))  # nothing new
    empty = daily(lab, repo, NOW + timedelta(days=1))
    assert stored() == stored(date(2026, 12, 7)) == [first, second]
    assert stored(date(2026, 12, 8)) == [empty]
    with pytest.raises(ReportNotFoundError):
        stored(date(2026, 12, 9))


def test_a_changed_report_is_not_trusted(lab: Lab) -> None:
    repo = lab.repo()
    run_id = daily(lab, repo)
    options = {"paths": lab.paths, "settings": SETTINGS, "git": lab.git_path}
    folder = report_by_id(repo, run_id, **options).folder  # type: ignore[arg-type]
    with (folder / "report.json").open("a") as handle:
        handle.write(" ")
    with pytest.raises(PersistError, match="changed after"):
        report_by_id(repo, run_id, **options)  # type: ignore[arg-type]


def test_another_repository_cannot_read_a_report(lab: Lab) -> None:
    one, two = lab.repo("one"), lab.repo("two")
    run_id = daily(lab, one)
    daily(lab, two)
    with pytest.raises(ReportNotFoundError):
        report_by_id(two, run_id, paths=lab.paths, settings=SETTINGS, git=lab.git_path)


def find(lab: Lab, repo: Path, text: str, **options: object) -> SearchResult:
    allow(lab.paths, repo)
    return search(repo, text, paths=lab.paths, settings=SETTINGS, git=lab.git_path,
                  **options)  # type: ignore[arg-type]  # fmt: skip


def test_search(lab: Lab) -> None:
    repo = lab.repo()
    (repo / "login_page.py").write_text("SECRETSOURCE\n")
    ben = commit(lab, repo, "Fix 100% of logins\n\nCloses ticket-77", **BEN)
    with pytest.raises(ReportNotFoundError):
        find(lab, repo, "fix")
    daily(lab, repo)

    def hits(text: str, **options: object) -> list[str]:
        return [f.sha for f in find(lab, repo, text, **options).found]

    for text in ("fix", "100%", "ticket-77", "login_page", ben[:8], ben):
        assert hits(text) == [ben], text
    # "%" and "_" are ordinary characters, short hex is not a SHA, and code is not stored.
    for text in ("1%s", "login%page", "loginXpage", ben[:3] + "zz", "SECRETSOURCE", "' OR 1=1 --"):
        assert hits(text) == [], text
    assert hits("fix", author="ada") == []
    assert hits("fix", author="ben", since=date(2026, 12, 1), until=date(2026, 12, 1)) == [ben]
    assert hits("fix", since=date(2026, 12, 2)) == []
    assert len(hits(".", limit=1)) == 1
    result = find(lab, repo, "login_page")
    assert result.found[0].matching_paths == ("login_page.py",)
    assert "Searched the 4 commits" in search_markdown(result)
    with pytest.raises(ConfigError):
        find(lab, repo, "  ")


def test_search_marks_commits_that_left_the_branch(lab: Lab) -> None:
    repo = lab.repo()
    commit(lab, repo, "first try")
    daily(lab, repo)
    lab.plain(repo, "commit", "-q", "--amend", "--allow-empty", "-m", "second try")
    daily(lab, repo)
    assert {f.subject: f.on_branch for f in find(lab, repo, "try").found} == {
        "first try": False, "second try": True,
    }  # fmt: skip


def test_history_features_need_access_and_storage(lab: Lab) -> None:
    repo = lab.repo()
    daily(lab, repo)
    lab.paths.permissions_file.unlink()
    with pytest.raises(SetupRequiredError):
        search(repo, "x", paths=lab.paths, settings=SETTINGS, git=lab.git_path)
    allow(lab.paths, repo)
    with pytest.raises(HistoryUnavailableError):
        search(repo, "x", paths=lab.paths, git=lab.git_path,
               settings=replace(SETTINGS, storage=StorageMode.NONE))  # fmt: skip
