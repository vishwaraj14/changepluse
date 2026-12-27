"""The command line, run in process with its own home folder."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from changeplus.cli import main as cli
from changeplus.config.paths import Paths
from changeplus.config.settings import load_settings
from tests.integration.test_collect import commit
from tests.security.conftest import Lab


class Shell:
    def __init__(self, lab: Lab) -> None:
        self.lab = lab

    def __call__(self, *args: object, exit_code: int = 0, answer: str | None = None) -> Result:
        result = CliRunner().invoke(cli.app, [str(a) for a in args], input=answer)
        assert result.exit_code == exit_code, (result.output, result.exception)
        return result

    def json(self, *args: object, exit_code: int = 0) -> Any:
        return json.loads(self(*args, "--format", "json", exit_code=exit_code).stdout)


@pytest.fixture
def shell(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Shell:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(lab.tmp / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(lab.tmp / "xdg-data"))
    monkeypatch.setenv("PATH", str(lab.git_path.parent))
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("COLUMNS", "200")
    return Shell(lab)


def today(lab: Lab, repo: Path, message: str) -> str:
    return commit(lab, repo, message, GIT_AUTHOR_DATE=datetime.now(UTC).strftime("%FT%TZ"))


def test_help_and_version(shell: Shell) -> None:
    text = shell("--help").output
    for command in ("init", "daily", "summary", "report", "standup", "search", "release", "mcp",
                    "changes", "activity", "migrate", "index", "backup"):  # fmt: skip
        assert command in text
        assert "Usage" in shell(command, "--help").output
    assert shell("--version").output.startswith("changeplus ")
    shell("nonsense", exit_code=2)


def test_first_use(lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = lab.repo("my-app")
    inside = repo / "deep/er"
    inside.mkdir(parents=True)
    monkeypatch.chdir(inside)
    for command in ("daily", "summary", "standup", "report"):
        assert "changeplus init" in shell(command, exit_code=1).stderr
    assert not (lab.tmp / "xdg-data/changeplus/changeplus.db").exists()

    out = shell("init", "--yes", "--author", 'Ada "A"').output
    assert f"Allowed: {repo}" in out
    paths = Paths.default()
    assert load_settings(paths.config_file).report.author == 'Ada "A"'
    assert "no change" in shell("init", "--yes").output
    assert shell("init", "--list").output == f"{repo}\n"
    for file in (paths.config_file, paths.permissions_file, paths.config_dir):
        assert file.stat().st_mode & 0o077 == 0

    new = today(lab, repo, "write docs")
    assert [c["sha"] for c in shell.json("summary")["results"][0]["commits"]] == [new]
    first = shell("daily")
    assert "Saved: " in first.stderr
    assert "write docs" in first.stdout
    assert "No changes." in shell("daily").stdout
    assert "write docs" in shell("report").stdout
    assert len(shell.json("report", "--list")) == 2
    run_id = shell.json("report", "--list")[0]["id"]
    assert shell("report", run_id).stdout == first.stdout
    assert "write docs" in shell("search", "DOCS").stdout


def test_access_needs_a_person_or_yes(
    lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    refused = shell("init", "--repo", repo, exit_code=1)
    assert "nobody can answer" in refused.stderr
    assert not Paths.default().permissions_file.exists()

    monkeypatch.setattr(cli, "_someone_is_there", lambda: True)
    shell("init", "--repo", repo, answer="n\n", exit_code=1)
    assert shell("init", "--list").output == ""
    asked = shell("init", "--repo", repo, answer="y\n").output
    assert "does not store source code" in asked
    assert shell("init", "--list").output == f"{repo}\n"


def test_revoking(lab: Lab, shell: Shell) -> None:
    one, two = lab.repo("one"), lab.repo("two")
    shell("init", "--yes", "--repo", one, "--repo", two)
    shell("init", "--revoke", "--repo", one)
    assert "init" in shell("summary", "--repo", one, exit_code=1).stderr
    shell("summary", "--repo", two)
    (two / ".git").rename(two / "gone")  # access can be withdrawn even when it is broken
    shell("init", "--revoke", "--repo", two)
    assert shell("init", "--list").output == ""


def test_init_refuses_what_is_not_a_safe_repository(lab: Lab, shell: Shell) -> None:
    plain = lab.tmp / "plain"
    plain.mkdir()
    shell("init", "--yes", "--repo", plain, exit_code=1)
    assert not Paths.default().permissions_file.exists()


def test_settings_file_is_never_replaced(lab: Lab, shell: Shell) -> None:
    file = Paths.default().config_file
    file.parent.mkdir(parents=True, mode=0o700)
    file.write_text('storage = "none"\n')
    out = shell("init", "--yes", "--repo", lab.repo(), "--author", "Ada").output
    assert "was not changed" in out
    assert file.read_text() == 'storage = "none"\n'


def test_new_settings_file_holds_the_defaults(lab: Lab, shell: Shell) -> None:
    shell("init", "--yes", "--repo", lab.repo())
    text = Paths.default().config_file.read_text()
    assert tomllib.loads(text) == {"report": {}}
    # Every suggested line is valid when the user removes the "# " in front of it.
    file = lab.tmp / "all.toml"
    file.write_text(re.sub(r"^# (?=\w+ = )", "", text, flags=re.M))
    settings = load_settings(file)
    assert (settings.report.author, settings.report.timezone) == ("Your Name", "Asia/Kolkata")


def test_several_repositories(lab: Lab, shell: Shell) -> None:
    one, two, secret = lab.repo("one"), lab.repo("two"), lab.repo("secret")
    shell("summary", "--all", exit_code=1)
    shell("init", "--yes", "--repo", one, "--repo", two)
    both = shell.json("summary", "--all", "--last", 1)
    assert [r["repository"] for r in both["results"]] == ["one", "two"]

    mixed = shell("summary", "--repo", secret, "--repo", two, "--last", 1, exit_code=1)
    assert "secret: ChangePlus may not read" in mixed.stderr
    assert "# Change summary: two" in mixed.stdout
    data = shell.json("daily", "--repo", secret, "--repo", two, exit_code=1)
    assert [r["repository"] for r in data["results"]] == ["two"]
    assert [(e["repository"], e["code"]) for e in data["errors"]] == [("secret", "setup_required")]
    shell("summary", "--all", "--repo", one, exit_code=1)


@pytest.mark.parametrize(
    "args",
    [("summary", "--date", "yesterday"), ("summary", "--date", "2026-01-01", "--since", "x"),
     ("summary", "--timezone", "Mars/Base"), ("summary", "--from", "nope"),
     ("daily", "--no-history"), ("daily", "--date", "2026-12-01", "--from", "HEAD"),
     ("report", "no-such-id"), ("report", "x", "--list"), ("report", "--date", "2020-01-01")],
)  # fmt: skip
def test_mistakes_get_a_message(
    lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    monkeypatch.chdir(lab.repo())
    shell("init", "--yes")
    shell("daily")
    result = shell(*args, exit_code=1)
    assert result.stderr.startswith("Error: ")
    assert "Traceback" not in result.output


def test_interrupted_run_is_repeated(
    lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    shell("init", "--yes", "--repo", repo)

    def crash(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("changeplus.core.daily.write_report", crash)
        shell("daily", "--repo", repo, exit_code=130)
    again = shell.json("daily", "--repo", repo)
    assert len(again["results"][0]["commits"]) == 3
    assert len(shell.json("report", "--list", "--repo", repo)) == 1


def test_no_command_uses_the_network(
    lab: Lab, shell: Shell, snapshot: Callable[[Path], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    monkeypatch.chdir(repo)
    seen: list[str] = []
    active = True

    def watch(event: str, _: object) -> None:
        if active and event.startswith("socket."):
            seen.append(event)

    sys.addaudithook(watch)
    before = snapshot(repo)
    for args in (("init", "--yes"), ("daily",), ("summary",), ("standup",), ("report",),
                 ("search", "x")):  # fmt: skip
        shell(*args)
    active = False
    assert seen == []
    assert snapshot(repo) == before
    assert os.environ["PATH"] == str(lab.git_path.parent)
