"""Whole daily runs: checkpoints, repeat runs, crashes, recovery and the report."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from changepulse.config.paths import repo_key
from changepulse.config.settings import ReportSettings, Settings
from changepulse.core import daily as daily_module
from changepulse.core.daily import DailyRequest, DailyResult, run_daily
from changepulse.models import (
    ConfigError,
    ReportMode,
    RunInProgressError,
    RunStatus,
    SetupRequiredError,
    StorageError,
)
from changepulse.reports import persist
from changepulse.storage.db import SQLiteStore
from tests.integration.test_collect import _partial, commit
from tests.markup import assert_no_foreign_markup, shown
from tests.security.conftest import Lab, Snapshot, allow

START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
SETTINGS = Settings(report=ReportSettings(timezone="Asia/Kolkata"))


class Daily:
    def __init__(self, lab: Lab) -> None:
        self.lab, self.at = lab, START

    def run(self, repo: Path, **options: object) -> DailyResult:
        allow(self.lab.paths, repo)
        request = DailyRequest(repo, **options)  # type: ignore[arg-type]
        return run_daily(request, paths=self.lab.paths, settings=SETTINGS, git=self.lab.git_path,
                         clock=lambda: self.at)  # fmt: skip

    def store(self) -> SQLiteStore:
        return SQLiteStore.open(self.lab.paths.database_file)

    def counts(self) -> dict[str, int]:
        store = self.store()
        try:
            return {t: store.count_rows(t) for t in ("commits", "file_changes", "ref_commits")}
        finally:
            store.close()

    def state(self) -> tuple[str | None, list[RunStatus]]:
        store = self.store()
        try:
            point = store.get_checkpoint(1, "refs/heads/main")
            statuses = sorted(r.status for r in store.list_runs(1))
            return point.last_sha if point else None, statuses
        finally:
            store.close()


@pytest.fixture
def daily(lab: Lab) -> Daily:
    return Daily(lab)


def shas(result: DailyResult) -> list[str]:
    return [c.sha for c in result.snapshot.commits]


def test_incremental_runs_report_each_commit_once(
    lab: Lab, daily: Daily, snapshot: Snapshot
) -> None:
    repo = lab.repo()
    old = lab.shas(repo)
    before = snapshot(repo)
    first = daily.run(repo)
    assert snapshot(repo) == before
    assert shas(first) == old[::-1]
    assert daily.state() == (old[0], [RunStatus.COMPLETE])

    counts = daily.counts()
    second = daily.run(repo)
    assert shas(second) == []
    assert second.stats.inserted_commits == second.stats.newly_reported == 0
    assert daily.counts() == counts
    assert b"No changes." in (second.folder / "report.md").read_bytes()
    third = daily.run(repo)
    for name in ("report.md", "report.json"):
        assert (third.folder / name).read_bytes() == (second.folder / name).read_bytes()

    new = commit(lab, repo, "new")
    assert shas(daily.run(repo)) == [new]


def test_report_folder_is_complete_and_private(lab: Lab, daily: Daily) -> None:
    result = daily.run(lab.repo())
    assert {p.name for p in result.folder.iterdir()} == {
        "report.md", "report.json", "manifest.json",
    }  # fmt: skip
    for path in (result.folder, *result.folder.iterdir()):
        assert path.stat().st_mode & 0o077 == 0
    latest = json.loads((result.folder.parent / "latest.json").read_text())
    assert latest == {"run_id": result.run_id}


def test_source_content_is_never_stored(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    marker = "SOURCE_LINE_MARKER_7f3a"
    (repo / "code.py").write_text(f"x = '{marker}'\n")
    commit(lab, repo, "add code")
    result = daily.run(repo)
    assert "code.py" in {f.path_display for f in result.snapshot.file_changes}
    for path in lab.paths.data_dir.rglob("*"):
        if path.is_file():
            assert marker.encode() not in path.read_bytes(), path


def test_emails_secrets_and_markup(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    token = "ghp_" + "Q7" * 18
    commit(lab, repo, f"<script>x</script> [a](http://e.invalid) \u202e {token}",
           GIT_AUTHOR_NAME="**Eve** `x`")  # fmt: skip
    result = daily.run(repo)
    text = (result.folder / "report.md").read_text()
    assert "<script>" not in text
    assert_no_foreign_markup(text)
    assert "<script>x</script> [a](http://e.invalid)" in shown(text)
    assert "\u202e" not in text
    assert "**Eve** `x`" in shown(text)
    for path in lab.paths.data_dir.rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path
    for name in ("report.md", "report.json"):
        assert b"ada@example.invalid" not in (result.folder / name).read_bytes()


def test_late_arrivals_are_separated(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    daily.run(repo)
    daily.at = START + timedelta(days=1)
    late = commit(lab, repo, "old work", GIT_AUTHOR_DATE="2026-12-01T00:00:00Z")
    fresh = commit(lab, repo, "new work", GIT_AUTHOR_DATE="2026-12-02T20:00:00Z")
    result = daily.run(repo)
    assert shas(result) == [late, fresh]
    assert result.snapshot.late == {late}
    text = (result.folder / "report.md").read_text()
    assert text.index("## Arrived late") < text.index("old work") < text.index("## Commits")


def test_activity_mode_selects_by_local_day_and_leaves_the_checkpoint(
    lab: Lab, daily: Daily
) -> None:
    repo = lab.repo()
    # Midnight on 5 December in India is 18:30 UTC the day before.
    outside = commit(lab, repo, "4 Dec", GIT_AUTHOR_DATE="2026-12-04T18:29:59Z")
    inside = commit(lab, repo, "5 Dec", GIT_AUTHOR_DATE="2026-12-04T18:30:00Z")
    result = daily.run(repo, mode=ReportMode.ACTIVITY, day=date(2026, 12, 5))
    assert shas(result) == [inside]
    assert daily.state()[0] is None
    assert {outside, inside} <= set(shas(daily.run(repo)))


def test_works_without_history(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    result = daily.run(repo, mode=ReportMode.ACTIVITY, day=date(2026, 12, 1), no_history=True)
    assert len(shas(result)) == 3
    assert not lab.paths.database_file.exists()


def test_empty_repository(lab: Lab, daily: Daily) -> None:
    empty = lab.tmp / "empty"
    lab.plain(lab.tmp, "init", "-q", str(empty))
    result = daily.run(empty)
    assert b"no commits yet" in (result.folder / "report.md").read_bytes()
    lab.plain(empty, "symbolic-ref", "HEAD", "refs/heads/main")
    first = commit(lab, empty, "first")
    assert shas(daily.run(empty)) == [first]


def test_rewritten_history_is_reported_and_recorded(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    tip = lab.shas(repo)[0]
    daily.run(repo)
    lab.plain(repo, "commit", "-q", "--amend", "-m", "amended")
    result = daily.run(repo)
    assert shas(result) == [lab.shas(repo)[0]]
    assert "no longer contains the last reported commit" in (
        result.folder / "report.md"
    ).read_text()
    store = daily.store()
    warnings = store.run_warnings(result.run_id)
    store.close()
    assert warnings[0].code == "history_rewritten"
    assert warnings[0].details["no_longer_on_branch"] == [tip]


def test_refusals_leave_nothing_behind(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    with pytest.raises(SetupRequiredError):
        run_daily(DailyRequest(repo), paths=lab.paths, git=lab.git_path)
    assert not lab.paths.reports_dir.exists()
    assert not lab.paths.database_file.exists()
    daily.run(repo)
    for options in ({"since": "HEAD~1"}, {"day": date(2026, 12, 1)}):
        with pytest.raises(ConfigError):
            daily.run(repo, **options)


# -- incomplete evidence ----------------------------------------------------


def test_incomplete_evidence_is_shown_and_later_completed(lab: Lab, daily: Daily) -> None:
    clone = _partial(lab, lab.repo(), "blob:none")
    first = daily.run(clone)
    text = (first.folder / "report.md").read_text()
    assert "line counts unknown" in text
    assert "at least" in text
    assert not json.loads((first.folder / "report.json").read_text())["totals"]["complete"]
    store = daily.store()
    seen = store._read("SELECT first_seen_at, incomplete FROM commits")
    assert {row["incomplete"] for row in seen} == {'["line_counts_missing"]'}
    store.close()

    # The user fetches the contents themselves; a later run that reads them fills the gap.
    lab.plain(clone, "rev-list", "--objects", "--all", "--missing=allow-any")
    for sha in lab.shas(clone):
        lab.plain(clone, "show", sha, env={"GIT_NO_LAZY_FETCH": "0"})
    daily.at = START + timedelta(days=1)
    daily.run(clone, mode=ReportMode.ACTIVITY, day=date(2026, 12, 1))
    store = daily.store()
    after = store._read("SELECT first_seen_at, incomplete FROM commits")
    files = store._read("SELECT stats_reliable, insertions FROM file_changes")
    store.close()
    assert {row["incomplete"] for row in after} == {"[]"}
    assert [r["first_seen_at"] for r in after] == [r["first_seen_at"] for r in seen]
    assert all(r["stats_reliable"] and r["insertions"] is not None for r in files)


def test_complete_evidence_is_never_replaced_by_incomplete(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    (repo / "long.txt").write_text("".join(f"{i}\n" for i in range(40)))
    commit(lab, repo, "add")
    (repo / "long.txt").rename(repo / "moved.txt")
    with (repo / "moved.txt").open("a") as handle:
        handle.write("more\n")
    commit(lab, repo, "rename")  # one entry when complete, two when contents are missing
    daily.run(repo)
    counts = daily.counts()
    blob = lab.plain(repo, "rev-parse", "HEAD:moved.txt").stdout.decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    again = daily.run(repo, mode=ReportMode.ACTIVITY, day=date(2026, 12, 1))
    assert any(c.incomplete for c in again.snapshot.commits)
    assert daily.counts() == counts
    store = daily.store()
    assert not store._read("SELECT 1 FROM file_changes WHERE stats_reliable = 0")
    assert not store._read("SELECT 1 FROM commits WHERE incomplete <> '[]'")
    store.close()


# -- crashes ----------------------------------------------------------------


def _fail(*_: object, **__: object) -> None:
    raise OSError(28, "No space left on device")


CRASHES: dict[str, tuple[object, str]] = {
    "collecting": (daily_module, "collect"),
    "rendering": (daily_module, "render"),
    "writing a file": (persist, "_write_new"),
    "syncing the folder": (persist, "_sync_folder"),
    "recording the run": (SQLiteStore, "complete_run"),
}


@pytest.mark.parametrize("step", CRASHES)
def test_failure_at_any_step_does_not_lose_commits(
    lab: Lab, daily: Daily, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    daily.run(repo)
    old = lab.shas(repo)[0]
    new = commit(lab, repo, "new")
    with monkeypatch.context() as patch:
        patch.setattr(*CRASHES[step], _fail)
        with pytest.raises(Exception, match=r"No space|cannot write"):
            daily.run(repo)
    assert daily.state() == (old, [RunStatus.COMPLETE, RunStatus.FAILED])
    result = daily.run(repo)
    assert shas(result) == [new]
    folder = result.folder.parent
    assert not list(folder.glob("*.tmp"))
    assert daily.state()[0] == new


KILL = """
import os, signal, sys
from datetime import datetime, UTC
from pathlib import Path
from changepulse.config.paths import Paths
from changepulse.core import daily
from changepulse.reports import persist
from changepulse.storage.db import SQLiteStore
repo, config, data, git, where = sys.argv[1:]
def die(*a, **k): os.kill(os.getpid(), signal.SIGKILL)
if where == "before the rename":
    persist._sync_folder = die
elif where == "after the rename":
    SQLiteStore.complete_run = die
elif where == "while collecting":
    daily.collect = die
daily.run_daily(daily.DailyRequest(Path(repo)), paths=Paths(Path(config), Path(data)),
                git=Path(git), clock=lambda: datetime(2026, 12, 2, 9, tzinfo=UTC))
"""


@pytest.mark.parametrize("where", ["while collecting", "before the rename", "after the rename"])
def test_sudden_death_is_recovered(lab: Lab, daily: Daily, where: str) -> None:
    repo = lab.repo()
    daily.run(repo)
    old = lab.shas(repo)[0]
    new = commit(lab, repo, "new")
    done = subprocess.run(
        [sys.executable, "-c", KILL, str(repo), str(lab.paths.config_dir),
         str(lab.paths.data_dir), str(lab.git_path), where],
        capture_output=True, timeout=30, check=False,
    )  # fmt: skip
    assert done.returncode == -signal.SIGKILL, done.stderr
    assert daily.state() == (old, [RunStatus.COMPLETE, RunStatus.RUNNING])
    result = daily.run(repo)
    assert shas(result) == [new]
    assert daily.state()[1] == [RunStatus.COMPLETE, RunStatus.COMPLETE, RunStatus.FAILED]
    folder = result.folder.parent
    assert not list(folder.glob("*.tmp"))
    orphans = list((folder / "orphaned").iterdir()) if (folder / "orphaned").exists() else []
    assert len(orphans) == (1 if where == "after the rename" else 0)


def test_only_one_run_at_a_time(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    key = repo_key(os.fspath(repo))
    with persist.repository_lock(lab.paths, key), pytest.raises(RunInProgressError):
        daily.run(repo)
    daily.run(repo)


def test_deleted_report_is_noticed_and_never_recreated_silently(lab: Lab, daily: Daily) -> None:
    repo = lab.repo()
    first = daily.run(repo)
    for path in first.folder.iterdir():
        path.unlink()
    first.folder.rmdir()
    daily.run(repo)
    assert daily.state()[1] == [RunStatus.COMPLETE, RunStatus.FILES_MISSING]


def test_unrecordable_failure_keeps_the_original_error(
    lab: Lab, daily: Daily, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise StorageError("also broken")

    monkeypatch.setattr(daily_module, "render", _fail)
    monkeypatch.setattr(SQLiteStore, "fail_run", refuse)
    with pytest.raises(OSError, match="No space") as caught:
        daily.run(lab.repo())
    assert "also broken" in caught.value.__notes__[0]
