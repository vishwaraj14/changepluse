"""What version 0.1.0 kept is brought over, and the old folders stay as they are."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from changeplus.cli.main import app
from changeplus.config.paths import Paths
from changeplus.config.permissions import code_access_granted, history_access_granted
from changeplus.config.settings import Settings, load_repo_config
from changeplus.core import migrate as module
from changeplus.core.daily import DailyRequest, run_daily
from changeplus.core.history import list_reports, report_by_id
from changeplus.core.migrate import RECORD, Migration, migrate, old_paths, read_record
from changeplus.models import StorageError
from changeplus.storage.db import SQLiteStore
from tests.integration.test_cli import Shell, shell  # noqa: F401 - a fixture
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, Snapshot, allow

ROOT = Path(__file__).parents[2]
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
Folders = tuple[Paths, Paths]


@pytest.fixture
def folders(lab: Lab) -> Folders:
    """Old folders with one report, and new ones that do not exist."""
    old = Paths(lab.tmp / "c/changepulse", lab.tmp / "d/changepulse")
    new = Paths(lab.tmp / "c/changeplus", lab.tmp / "d/changeplus")
    repo = lab.repo()
    allow(old, repo)
    old.config_file.write_text('# mine\n[report]\nauthor = "Ada"\n')
    run_daily(DailyRequest(repo), paths=old, git=lab.git_path)
    old.database_file.with_name("changeplus.db").rename(old.data_dir / "changepulse.db")
    return old, new


def go(folders: Folders) -> Migration:
    return migrate(*folders, now=NOW)


def rows(database: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database)) as db:
        return db.execute(sql).fetchall()


def contents(root: Path) -> dict[str, bytes]:
    """Without the empty files that SQLite may leave next to a database it reads."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and not p.name.endswith(("-shm", "-wal"))}  # fmt: skip


def test_everything_is_copied_and_the_old_folders_stay(lab: Lab, folders: Folders) -> None:
    old, new = folders
    repo = lab.tmp / "repo"
    before = contents(lab.tmp / "c"), contents(lab.tmp / "d")
    done = go(folders)
    assert (done.settings_from, done.data_from) == (old.config_dir, old.data_dir)
    assert done.not_copied == ()
    after = contents(lab.tmp / "c"), contents(lab.tmp / "d")
    for was, now in zip(before, after, strict=True):
        assert {k: v for k, v in now.items() if k.startswith("changepulse/")} == was

    assert new.config_file.read_bytes() == old.config_file.read_bytes()
    assert history_access_granted(new.permissions_file, repo)
    assert not code_access_granted(new.permissions_file, repo)
    assert done.rows is not None
    assert done.rows["commits"] == 3
    # Reports are read from the new place, even once the old one is gone.
    shutil.rmtree(old.data_dir)
    (run,) = list_reports(repo, paths=new, settings=Settings())
    assert run.output_dir is not None
    assert run.output_dir.startswith(f"{new.data_dir}/")
    assert "3 commits" in report_by_id(repo, run.id, paths=new, settings=Settings()).markdown()
    # The next report starts where the last one ended.
    commit(lab, repo, "one more")
    assert len(run_daily(DailyRequest(repo), paths=new, git=lab.git_path).snapshot.commits) == 1


def test_the_copies_are_private_and_the_backup_is_unchanged(folders: Folders) -> None:
    old, new = folders
    done = go(folders)
    assert done.backup == new.data_dir / "backups/changepulse-20261227T120000Z.db"
    for folder in (new.config_dir, new.data_dir):
        for path in (folder, *folder.rglob("*")):
            assert not path.stat().st_mode & 0o077, path
    query = "SELECT * FROM runs"
    assert rows(done.backup, query) == rows(old.data_dir / "changepulse.db", query)
    assert rows(done.backup, query) != rows(new.database_file, query)
    assert rows(done.backup, "SELECT * FROM commits") == rows(
        new.database_file, "SELECT * FROM commits"
    )
    record = read_record(new)
    assert record is not None
    assert (record["from"], record["at"]) == (str(old.data_dir), "2026-12-27T12:00:00.000000Z")


def test_repeating_it_changes_nothing(folders: Folders, snapshot: Snapshot) -> None:
    old, new = folders
    go(folders)
    allow(new, Path("/another"))
    before = snapshot(new.data_dir), snapshot(new.config_dir)
    assert not go(folders).happened
    new.permissions_file.unlink()
    shutil.rmtree(new.config_dir)
    assert not go(folders).happened, "permissions that were removed do not come back"
    assert snapshot(new.data_dir) == before[0]
    # Going back: without the new folders everything starts again.
    shutil.rmtree(new.data_dir)
    assert go(folders).data_from == old.data_dir


def test_data_still_in_the_wal_file_is_copied(lab: Lab, folders: Folders) -> None:
    """The old program was killed, or still runs, before SQLite moved its last changes."""
    old, new = folders
    source = old.data_dir / "changepulse.db"
    with closing(sqlite3.connect(source, isolation_level=None)) as running:
        assert running.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        running.execute("INSERT INTO audit (at, actor, action, target) VALUES ('t','a','late','x')")
        assert source.with_name("changepulse.db-wal").stat().st_size > 0
        main_file = source.read_bytes()
        assert b"late" not in main_file
        done = go(folders)
        assert source.read_bytes() == main_file
    for database in (new.database_file, done.backup):
        assert database is not None
        assert rows(database, "SELECT target FROM audit WHERE action = 'late'") == [("x",)]
        assert not database.with_name(database.name + "-wal").exists()


def test_a_write_that_was_not_finished_is_left_out(folders: Folders) -> None:
    old, new = folders
    with closing(sqlite3.connect(old.data_dir / "changepulse.db", isolation_level=None)) as busy:
        busy.execute("BEGIN IMMEDIATE")
        busy.execute("INSERT INTO audit (at, actor, action, target) VALUES ('t','a','half','x')")
        go(folders)
        busy.execute("ROLLBACK")
    assert rows(new.database_file, "SELECT * FROM audit WHERE action = 'half'") == []


@pytest.mark.parametrize("damage", [b"not a database", b"SQLite format 3\0" + b"x" * 9000])
def test_a_damaged_database_stops_it_and_leaves_nothing(folders: Folders, damage: bytes) -> None:
    old, new = folders
    source = old.data_dir / "changepulse.db"
    good = source.read_bytes()
    source.write_bytes(damage)
    with pytest.raises(StorageError, match="could not be copied") as caught:
        go(folders)
    assert str(old.data_dir) in (caught.value.hint or "")
    assert source.read_bytes() == damage
    assert not new.data_dir.exists()
    assert list(new.data_dir.parent.glob("*.copying")) == []
    source.write_bytes(good)
    assert go(folders).data_from is not None


@pytest.mark.parametrize("step", ["_copy_tree", "_copy_database", "_publish", "_copy_file"])
def test_a_failure_at_any_step_can_be_repeated(
    folders: Folders, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    old, new = folders

    def fail(*_: object) -> None:
        raise OSError(28, "No space left on device")

    before = contents(old.data_dir)
    with monkeypatch.context() as patch:
        patch.setattr(module, step, fail)
        with pytest.raises(StorageError, match="No space left"):
            go(folders)
    assert not new.data_dir.exists()
    assert contents(old.data_dir) == before
    assert list(new.data_dir.parent.glob("*.copying")) == []
    assert list(new.config_dir.parent.glob("*.copying")) == []
    go(folders)
    assert history_access_granted(new.permissions_file, new.data_dir.parents[1] / "repo")
    assert rows(new.database_file, "SELECT count(*) FROM commits") == [(3,)]


def test_two_at_the_same_time(folders: Folders) -> None:
    results: list[Migration] = []
    threads = [threading.Thread(target=lambda: results.append(go(folders))) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 6
    assert sum(r.data_from is not None for r in results) == 1
    assert sum(r.settings_from is not None for r in results) == 1
    assert sorted(p.name for p in folders[1].data_dir.parent.iterdir()) == [
        "changeplus", "changepulse",
    ]  # fmt: skip


def test_links_are_not_followed(lab: Lab, folders: Folders) -> None:
    old, new = folders
    secret = lab.tmp / "secret"
    secret.write_text("SECRET")
    (old.reports_dir / "link").symlink_to(secret)
    os.mkfifo(old.reports_dir / "pipe")
    assert go(folders).not_copied == ("reports/link", "reports/pipe")
    assert b"SECRET" not in b"".join(contents(new.data_dir).values())

    shutil.rmtree(new.data_dir)
    database = old.data_dir / "changepulse.db"
    database.rename(lab.tmp / "elsewhere.db")
    database.symlink_to(lab.tmp / "elsewhere.db")
    with pytest.raises(StorageError, match="symbolic link"):
        go(folders)


def test_permissions_that_others_could_write_are_not_trusted(folders: Folders) -> None:
    old, new = folders
    old.permissions_file.chmod(0o666)
    with pytest.raises(StorageError, match="not trusted"):
        go(folders)
    assert not new.config_dir.exists()


def test_settings_that_are_a_link_are_copied_as_a_file(lab: Lab, folders: Folders) -> None:
    old, new = folders
    old.config_file.rename(lab.tmp / "dotfile.toml")
    old.config_file.symlink_to(lab.tmp / "dotfile.toml")
    go(folders)
    assert not new.config_file.is_symlink()
    assert "Ada" in new.config_file.read_text()


@pytest.mark.parametrize("have", ["nothing", "settings", "data"])
def test_old_folders_that_are_incomplete(folders: Folders, have: str) -> None:
    old, new = folders
    if have != "settings":
        shutil.rmtree(old.config_dir)
    if have != "data":
        shutil.rmtree(old.data_dir)
    done = go(folders)
    assert (done.settings_from is not None, done.data_from is not None) == (
        have == "settings", have == "data",
    )  # fmt: skip
    assert new.config_dir.exists() == (have == "settings")
    assert new.data_dir.exists() == (have == "data")


def test_empty_old_folders_are_not_called_a_copy(folders: Folders) -> None:
    """0.1.0 made its data folder even when it then refused to go on."""
    old, new = folders
    for folder in (old.config_dir, old.data_dir):
        shutil.rmtree(folder)
        folder.mkdir()
    assert not go(folders).happened
    assert not new.config_dir.exists()
    assert not new.data_dir.exists()


def test_without_a_database(folders: Folders) -> None:
    """With storage = "none" there is only an audit log."""
    old, new = folders
    (old.data_dir / "changepulse.db").unlink()
    old.audit_log.write_text("{}\n")
    done = go(folders)
    assert (done.backup, done.rows) == (None, None)
    assert new.audit_log.read_text() == "{}\n"


def test_the_database_is_upgraded_after_the_copy(folders: Folders) -> None:
    """The copy keeps the schema of 0.1.0. Opening it adds the tables of the index."""
    old, new = folders
    with closing(sqlite3.connect(old.data_dir / "changepulse.db", isolation_level=None)) as db:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                                  " AND name LIKE 'index%' ORDER BY rowid DESC").fetchall():
            db.execute(f"DROP TABLE {name}")
        db.execute("PRAGMA user_version = 2")
    go(folders)
    assert rows(new.database_file, "PRAGMA user_version") == [(2,)]
    before = rows(new.database_file, "SELECT * FROM runs")
    SQLiteStore.open(new.database_file).close()
    assert rows(new.database_file, "PRAGMA user_version") == [(3,)]
    assert rows(new.database_file, "SELECT * FROM runs") == before
    assert len(list((new.data_dir / "backups").glob("changeplus-schema2-*.db"))) == 1
    assert rows(old.data_dir / "changepulse.db", "PRAGMA user_version") == [(2,)]


# -- commands ---------------------------------------------------------------------------


@pytest.fixture
def old_home(lab: Lab, shell: Shell) -> Callable[[], Path]:  # noqa: F811
    """Folders under the old name, made by the present commands."""

    def make() -> Path:
        repo = lab.repo("project")
        shell("init", "--yes", "--author", "Ada", "--repo", repo)
        shell("daily", "--repo", repo)
        paths, old = Paths.default(), old_paths()
        paths.config_dir.rename(old.config_dir)
        paths.data_dir.rename(old.data_dir)
        (old.data_dir / "changeplus.db").rename(old.data_dir / "changepulse.db")
        with closing(sqlite3.connect(old.data_dir / "changepulse.db")) as db, db:
            db.execute("UPDATE runs SET output_dir = replace(output_dir, 'changeplus', ?)",
                       ("changepulse",))  # fmt: skip
        return repo

    return make


def test_the_first_command_brings_everything_over(
    shell: Shell, old_home: Callable[[], Path]  # noqa: F811
) -> None:
    repo = old_home()
    first = shell("search", "commit", "--repo", repo, "--format", "json")
    assert len(json.loads(first.stdout)["results"][0]["commits"]) == 3, "output stays clean"
    assert "ChangePlus copied what version 0.1.0 kept" in first.stderr
    assert str(old_paths().data_dir) in first.stderr
    second = shell("report", "--repo", repo)
    assert "3 commits" in second.stdout
    assert second.stderr == ""
    assert "No changes" in shell("daily", "--repo", repo).stdout
    assert "Already copied on 20" in shell("migrate").stdout


def test_the_command_says_why_nothing_was_copied(
    lab: Lab, shell: Shell, old_home: Callable[[], Path]  # noqa: F811
) -> None:
    assert "nothing from version 0.1.0" in shell("migrate").stdout
    old_home()
    assert "history, reports and releases" in shell("migrate").stderr
    (Paths.default().data_dir / RECORD).unlink()
    assert "the two are not merged" in shell("migrate").stdout


def test_help_and_version_copy_nothing(
    shell: Shell, old_home: Callable[[], Path]  # noqa: F811
) -> None:
    old_home()
    for args in (["--help"], ["--version"], ["daily", "--help"]):
        shell(*args)
    assert not Paths.default().data_dir.exists()


def test_the_old_command_forwards(lab: Lab) -> None:
    env = {"HOME": str(lab.tmp), "PATH": str(lab.git_path.parent),
           "PYTHONPATH": str(ROOT / "compat/changepulse-dev/src")}  # fmt: skip

    def old_command(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "changepulse", *args], env=env, text=True,
                              cwd=lab.tmp, capture_output=True, timeout=30,
                              check=False)  # fmt: skip

    version = old_command("--version")
    assert version.stdout.startswith("changeplus ")
    assert version.stderr == "", "a program that starts it gets no extra text"
    assert old_command("nonsense").returncode == 2


def test_the_old_repository_settings_file_still_works(tmp_path: Path) -> None:
    (tmp_path / ".changepulse.toml").write_text('labels = ["old"]\n')
    assert load_repo_config(tmp_path).labels == ("old",)
    (tmp_path / ".changeplus.toml").write_text('labels = ["new"]\n')
    assert load_repo_config(tmp_path).labels == ("new",)


@pytest.mark.parametrize("fails", [False, True])
def test_one_folder_for_settings_and_data(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """As on macOS. Nothing may be left out, and a problem may leave nothing half-done."""
    old, new = (Paths(lab.tmp / f"App Support/{n}", lab.tmp / f"App Support/{n}")
                for n in ("changepulse", "changeplus"))  # fmt: skip
    old.data_dir.mkdir(parents=True, mode=0o700)
    repo = lab.repo()
    allow(old, repo)
    old.config_file.write_text('[report]\nauthor = "Ada"\n')
    run_daily(DailyRequest(repo), paths=old, git=lab.git_path)
    old.database_file.rename(old.data_dir / "changepulse.db")
    if fails:
        monkeypatch.setattr(module, "_copy_database", Mock(side_effect=OSError("disk")))
        with pytest.raises(StorageError, match="disk"):
            migrate(old, new, now=NOW)
        assert [p.name for p in new.data_dir.parent.iterdir()] == ["changepulse"]
        return
    done = migrate(old, new, now=NOW)
    assert (done.settings_from, done.data_from) == (old.config_dir, old.data_dir)
    assert done.backup is not None
    assert done.backup.exists()
    assert new.config_file.read_text() == old.config_file.read_text()
    assert history_access_granted(new.permissions_file, repo)
    assert len(list_reports(repo, paths=new, settings=Settings(), git=lab.git_path)) == 1
    assert not migrate(old, new, now=NOW).happened


def test_no_help_text_has_another_product_name(shell: Shell) -> None:  # noqa: F811
    names = [command.name or command.callback.__name__ for command in app.registered_commands
             if command.callback]  # fmt: skip
    assert "migrate" in names
    for args in ([], *([name.replace("_", "-")] for name in names)):
        text = shell(*args, "--help").stdout
        assert "Usage: " in text
        assert "changepulse" not in text.casefold()
