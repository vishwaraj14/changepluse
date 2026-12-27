"""The runner's own rules, using a stand-in git program where git's behaviour is irrelevant."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from changepulse.analysis.languages import CODE_PATHS
from changepulse.collectors.git import (
    LOG_FORMAT,
    REF_FORMAT,
    GitLimits,
    GitRepository,
    _environment,
    open_repository,
)
from changepulse.collectors.patches import PATCH
from changepulse.config.paths import Paths
from changepulse.models import (
    GitCommandRefusedError,
    GitError,
    GitOutputLimitError,
    GitTimeoutError,
    GitUnavailableError,
    MissingObjectError,
    SetupRequiredError,
    StorageError,
    UnknownRefError,
)

A, B = "a" * 40, "b" * 40
NUMSTAT = ("-z", "-r", "-M", "--numstat", "--no-ext-diff", "--no-textconv")
LOG = ("--no-walk=unsorted", "--stdin", "-z", "--no-mailmap", "--no-color",
       f"--format={LOG_FORMAT}")  # fmt: skip

FAKE = """#!/bin/sh
echo "$*" >> '{log}'
case "$*" in
  --version) echo "git version {version}" ;;
  "config --file"*) exit 1 ;;
  *--show-toplevel) echo '{root}' ;;
  *--absolute-git-dir) echo '{root}/.git' ;;
  *) {action} ;;
esac
"""


class Bench:
    def __init__(self, tmp: Path) -> None:
        self.tmp, self.root = tmp, tmp / "repo"
        for name in ("objects", "refs"):
            (self.root / ".git" / name).mkdir(parents=True)
        (self.root / ".git/HEAD").write_text("ref: refs/heads/main\n")
        (self.root / ".git/config").write_text("")
        self.paths = Paths(tmp / "config", tmp / "data")
        self.log = tmp / "calls"
        self.git = tmp / "fake-git"

    def program(self, action: str = "true", version: str = "2.40.0") -> Path:
        self.git.write_text(
            FAKE.format(log=self.log, version=version, root=self.root, action=action)
        )
        self.git.chmod(0o755)
        return self.git

    def grant(self, value: str = "true") -> None:
        self.paths.config_dir.mkdir(exist_ok=True)
        self.paths.permissions_file.write_text(
            f"version = 1\n[repositories.'{self.root}']\nhistory = {value}\n"
        )
        self.paths.permissions_file.chmod(0o600)

    def open(self, action: str = "true", *, granted: bool = True,
             limits: GitLimits | None = None) -> GitRepository:  # fmt: skip
        if granted:
            self.grant()
        repo = open_repository(self.root, paths=self.paths, git=self.program(action), limits=limits)
        self.log.write_text("")
        return repo


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


REFUSED: list[tuple[str, tuple[str, ...], list[str] | None]] = [
    # not on the list at all
    ("fetch", (), None), ("gc", (), None), ("status", (), None), ("diff", (A, B), None),
    ("config", ("--get", "user.name"), None), ("ls-remote", ("origin",), None),
    ("update-ref", ("HEAD", A), None), ("-c", ("core.pager=x", "log"), None), ("", (), None),
    # writes files
    ("rev-list", ("--output=/tmp/x", A), None),
    ("log", (*LOG, "--output=/tmp/x"), [A]),
    ("diff-tree", (*NUMSTAT, "--output=/tmp/x", A, B), None),
    ("symbolic-ref", ("HEAD", "refs/heads/x"), None), ("symbolic-ref", ("-d", "HEAD"), None),
    # runs programs
    ("diff-tree", (*NUMSTAT, "--ext-diff", A, B), None),
    ("diff-tree", (*NUMSTAT, "--textconv", A, B), None),
    ("cat-file", ("--textconv", A), None), ("cat-file", ("--filters", A), None),
    ("log", (*LOG, "--show-signature"), [A]), ("log", (*LOG[:-1], "--format=%GG"), [A]),
    ("for-each-ref", ("--format=%(signature)", "refs/heads"), None),
    # a mandatory safety option left out
    ("diff-tree", (*(o for o in NUMSTAT if o != "--no-ext-diff"), A, B), None),
    ("diff-tree", (*(o for o in NUMSTAT if o != "--no-textconv"), A, B), None),
    ("log", tuple(o for o in LOG if o != "--no-mailmap"), [A]),
    # refs or paths where only full SHAs belong
    ("rev-list", ("HEAD",), None), ("rev-list", ("--all",), None), ("rev-list", (), None),
    ("rev-list", (A + "\n",), None), ("rev-list", (A, "--", "file"), None),
    ("rev-list", (A, "--topo-order"), None), ("rev-list", ("--max-count=1x", A), None),
    ("cat-file", ("-t", "HEAD:file"), None), ("merge-base", (A,), None),
    ("rev-parse", ("--verify", "HEAD"), None), ("for-each-ref", (f"--format={REF_FORMAT}",), None),
    # standard input
    ("log", LOG, None), ("log", LOG, ["--all"]), ("log", LOG, [A, "--output=/tmp/x"]),
    ("log", LOG, [A + "\n--all"]), ("log", LOG, [A[:12]]), ("log", LOG, [A, A]),
    ("cat-file", ("-t", A), [A]),
    # source code: any file outside the fixed list of source file names
    ("diff-tree", (*PATCH, "--stdin"), [A]), ("diff-tree", (*PATCH, A, B), None),
    ("diff-tree", (*PATCH, "--stdin", "--"), [A]),
    ("diff-tree", (*PATCH, "--stdin", "--", ".env"), [A]),
    ("diff-tree", (*PATCH, "--stdin", "--", *CODE_PATHS[1:]), [A]),
    ("diff-tree", (*PATCH, "--stdin", "--", *CODE_PATHS, ":(glob)**"), [A]),
    ("diff-tree", (*PATCH, "--stdin", "--", ":(glob)**", *CODE_PATHS), [A]),
    ("diff-tree", (*NUMSTAT, "--stdin", "-p"), [A]),
    ("diff-tree", (*(o for o in PATCH if o != "--no-ext-diff"), "--stdin", "--", *CODE_PATHS), [A]),
    ("cat-file", ("--batch",), None), ("cat-file", ("--batch",), ["HEAD:.env"]),
    ("ls-tree", ("-r", "-z", "--full-tree", "HEAD"), None), ("ls-tree", ("-r", "-z", A), None),
    ("ls-tree", ("-r", "-z", "--full-tree", A, "folder"), None), ("ls-tree", (A,), None),
    ("cat-file", ("--batch", "--textconv"), [A]), ("cat-file", ("-p", A), None),
]  # fmt: skip


@pytest.mark.parametrize(("subcommand", "args", "shas"), REFUSED)
def test_unlisted_commands_are_refused_before_git_starts(
    bench: Bench, subcommand: str, args: tuple[str, ...], shas: list[str] | None
) -> None:
    repo = bench.open()
    with pytest.raises(GitCommandRefusedError):
        repo.run(subcommand, *args, shas=shas)
    assert bench.log.read_text() == ""


def test_history_needs_access_and_checks_do_not(bench: Bench) -> None:
    repo = bench.open(granted=False)
    assert repo.run("rev-parse", "--show-toplevel").stdout
    bench.log.write_text("")
    for call in (
        lambda: repo.run("rev-list", A),
        lambda: repo.run("log", *LOG, shas=[A]),
        lambda: repo.resolve_ref("HEAD"),
    ):
        with pytest.raises(SetupRequiredError) as caught:
            call()
        assert caught.value.code == "setup_required"
        assert "changepulse init" in str(caught.value)
    assert bench.log.read_text() == ""


def test_empty_input_does_not_start_git(bench: Bench) -> None:
    """`git log --stdin` with no input would describe HEAD."""
    repo = bench.open()
    assert repo.run("log", *LOG, shas=[]).stdout == b""
    assert bench.log.read_text() == ""


def test_environment_is_built_from_scratch(tmp_path: Path) -> None:
    env = _environment(tmp_path / "empty", tmp_path / "repo")
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["GIT_ALLOW_PROTOCOL"] == ""
    for name in ("HOME", "PATH", "XDG_CONFIG_HOME", "GIT_EXEC_PATH"):
        assert env[name] == str(tmp_path / "empty")
    assert not os.path.lexists(env["GIT_CONFIG_GLOBAL"])
    assert env["GIT_CEILING_DIRECTORIES"] == str(tmp_path)


def test_child_gets_only_that_environment(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_API_KEY", "supersecretvalue")
    out = bench.tmp / "env"
    repo = bench.open(f"/usr/bin/env > '{out}'")
    repo.run("rev-list", A)
    names = {line.partition("=")[0] for line in out.read_text().splitlines()}
    expected = set(_environment(bench.paths.git_home_dir, bench.root))
    assert names - {"PWD", "SHLVL", "_", "OLDPWD"} == expected


def test_timeout_kills_git_and_its_children(bench: Bench) -> None:
    pid_file = bench.tmp / "pid"
    repo = bench.open(
        f"/bin/sleep 30 & echo $! > '{pid_file}'; wait", limits=GitLimits(history_seconds=0.5)
    )
    started = time.monotonic()
    with pytest.raises(GitTimeoutError):
        repo.run("rev-list", A)
    assert time.monotonic() - started < 5
    child = Path(f"/proc/{pid_file.read_text().strip()}/stat")
    for _ in range(100):  # the killed child may briefly remain as a zombie
        if not child.exists() or child.read_text().split()[2] == "Z":
            return
        time.sleep(0.02)
    pytest.fail("the child process is still running")


def test_timeout_when_git_closes_its_output_but_keeps_running(bench: Bench) -> None:
    repo = bench.open("exec >&- 2>&-; /bin/sleep 30", limits=GitLimits(history_seconds=0.5))
    with pytest.raises(GitTimeoutError):
        repo.run("rev-list", A)


def test_too_much_output_is_an_error_not_a_truncation(bench: Bench) -> None:
    repo = bench.open(
        "while :; do echo 0123456789; done", limits=GitLimits(output_bytes=100_000)
    )
    with pytest.raises(GitOutputLimitError):
        repo.run("rev-list", A)


def test_output_exactly_at_the_limit_is_returned(bench: Bench) -> None:
    repo = bench.open("printf 0123456789", limits=GitLimits(output_bytes=4096))
    assert repo.run("rev-list", A).stdout == b"0123456789"


def test_large_error_output_does_not_block(bench: Bench) -> None:
    noise = "i=0; while [ $i -lt 20000 ]; do echo supersecretvalue >&2; i=$((i+1)); done; exit 3"
    repo = bench.open(noise)
    with pytest.raises(GitError) as caught:
        repo.run("rev-list", A)
    assert "exit code 3" in str(caught.value)
    assert "supersecret" not in str(caught.value)


def test_large_input_to_a_program_that_ignores_it(bench: Bench) -> None:
    repo = bench.open("exit 0")
    shas = [f"{i:040x}" for i in range(20_000)]
    assert repo.run("log", *LOG, shas=shas).exit_code == 0


def test_success_with_error_output_is_flagged(bench: Bench) -> None:
    result = bench.open("echo partial; echo problem >&2").run("rev-list", A)
    assert result.reported_problem
    assert result.stdout == b"partial\n"


def test_missing_object_warning_is_an_error_even_on_success(bench: Bench) -> None:
    repo = bench.open("echo partial; echo 'warning: lazy fetching disabled' >&2")
    with pytest.raises(MissingObjectError):
        repo.run("rev-list", A)


def test_crash_and_allowed_exit_codes(bench: Bench) -> None:
    with pytest.raises(GitError, match="signal 9"):
        bench.open("kill -9 $$").run("rev-list", A)
    assert bench.open("exit 1").run("merge-base", "--is-ancestor", A, B).exit_code == 1
    with pytest.raises(GitError):
        bench.open("exit 1").run("rev-list", A)


def test_git_disappearing_is_reported(bench: Bench) -> None:
    repo = bench.open()
    bench.git.unlink()
    with pytest.raises(GitUnavailableError):
        repo.run("rev-list", A)


@pytest.mark.parametrize(
    "ref",
    ["", "-x", "--all", "a:b", ":/text", "HEAD^{/text}", "a\nb", "a\0b", "a\x1b[31m", "x" * 2000],
)
def test_strange_refs_never_reach_git(bench: Bench, ref: str) -> None:
    repo = bench.open()
    with pytest.raises(UnknownRefError) as caught:
        repo.resolve_ref(ref)
    assert str(caught.value).isprintable()
    assert bench.log.read_text() == ""


def test_choosing_the_git_program(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    def attempt(git: Path | None) -> None:
        open_repository(bench.root, paths=bench.paths, git=git)

    with pytest.raises(GitUnavailableError, match="absolute"):
        attempt(Path("git"))
    with pytest.raises(GitUnavailableError, match="not a program"):
        attempt(bench.tmp / "absent")
    with pytest.raises(GitUnavailableError, match="too old"):
        attempt(bench.program(version="2.29.9"))
    with pytest.raises(GitUnavailableError, match="does not behave like git"):
        attempt(bench.program(version="x"))

    inside = bench.root / "git"
    shutil.copy(bench.program(), inside)
    link = bench.tmp / "link"
    link.symlink_to(inside)
    for hidden in (inside, link):
        with pytest.raises(GitUnavailableError, match="inside the repository"):
            attempt(hidden)

    # A relative PATH entry could name a program inside the repository.
    monkeypatch.chdir(bench.root)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "relative"]))
    with pytest.raises(GitUnavailableError, match="not found"):
        attempt(None)
    named = bench.tmp / "bin"
    named.mkdir()
    shutil.copy(bench.git, named / "git")
    (named / "git").write_text(bench.git.read_text().replace("version x", "version 2.40.0"))
    monkeypatch.setenv("PATH", f".{os.pathsep}{named}")
    attempt(None)


def test_git_home_must_stay_empty(bench: Bench) -> None:
    repo = bench.open()
    planted = bench.paths.git_home_dir / ".gitconfig"
    planted.write_text("[core]\n")
    with pytest.raises(StorageError, match="must stay empty"):
        repo.run("rev-list", A)
    assert planted.exists()  # never deleted
    planted.unlink()
    assert bench.paths.git_home_dir.stat().st_mode & 0o777 == 0o700
