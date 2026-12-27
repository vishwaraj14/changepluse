"""Fixtures for tests that run the safe Git runner against real git binaries.

``CHANGEPULSE_TEST_GIT`` lists the binaries, as for the tests in ``tests/compat``. Without it, these
tests still run, using the git found on this machine.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from changepulse.collectors.git import GitLimits, GitRepository, open_repository
from changepulse.config.paths import Paths
from tests.compat.harness import GitBin, discover_git_bins

_IDENTITY = {
    "GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.invalid",
    "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.invalid",
    "GIT_AUTHOR_DATE": "2026-12-01T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-01T10:00:00Z",
}  # fmt: skip


def _bins() -> list[GitBin]:
    found = discover_git_bins()
    system = shutil.which("git")
    return found or ([GitBin(system, "git version 0.0.0")] if system else [])


_BINS = _bins()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "git_path" in metafunc.fixturenames:
        metafunc.parametrize("git_path", [Path(b.path) for b in _BINS],
                             ids=[b.label for b in _BINS], scope="session")  # fmt: skip


def allow(paths: Paths, root: Path, *, code: bool = False) -> None:
    """Grant repository access the way `changepulse init` will, or `init --code`."""
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.permissions_file.write_text(
        f"version = 1\n[repositories.'{os.path.realpath(root)}']\nhistory = true\n"
        + ("code = true\n" if code else "")
    )
    paths.permissions_file.chmod(0o600)


@dataclass
class Lab:
    """One temporary world: a git binary, repositories, and ChangePulse's own folders."""

    git_path: Path
    tmp: Path
    template: Path
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        home = self.tmp / "plain-home"
        home.mkdir()
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LC_ALL": "C",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                    **_IDENTITY}  # fmt: skip
        self.paths = Paths(self.tmp / "config", self.tmp / "data")

    def plain(self, repo: Path, *args: str, stdin: bytes = b"", check: bool = True,
              env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:  # fmt: skip
        """Ordinary, unprotected git: builds fixtures and proves that attacks work."""
        done = subprocess.run([str(self.git_path), "-C", str(repo), *args], input=stdin,
                              env={**self.env, **(env or {})}, capture_output=True, timeout=30,
                              check=False)  # fmt: skip
        assert not check or done.returncode == 0, done.stderr
        return done

    def repo(self, name: str = "repo") -> Path:
        """A copy of a three-commit repository."""
        target = self.tmp / name
        shutil.copytree(self.template, target, symlinks=True)
        return target

    def shas(self, repo: Path) -> list[str]:
        return self.plain(repo, "rev-list", "HEAD").stdout.decode().split()

    def open(self, repo: Path, *, granted: bool = True, limits: GitLimits | None = None,
             git: Path | None = None) -> GitRepository:  # fmt: skip
        if granted:
            allow(self.paths, repo)
        return open_repository(repo, paths=self.paths, git=git or self.git_path, limits=limits)


@pytest.fixture(scope="session")
def _template(git_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("template")
    (root / "w").mkdir()
    lab = Lab(git_path, root / "w", root)
    repo = root / "repo"
    repo.mkdir()
    lab.plain(repo, "init", "-q")
    lab.plain(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    for i in range(3):
        (repo / "file.txt").write_text("line\n" * (i + 1))
        (repo / f"new{i}.txt").write_text(f"{i}\n")
        lab.plain(repo, "add", ".")
        lab.plain(repo, "commit", "-q", "-m", f"commit {i}")
    return repo


@pytest.fixture
def lab(git_path: Path, _template: Path, tmp_path: Path) -> Lab:
    return Lab(git_path, tmp_path, _template)


Snapshot = Callable[[Path], dict[str, tuple[int, int, str]]]


@pytest.fixture
def snapshot() -> Snapshot:
    """Every path's mode, change time and content, to prove nothing was modified."""

    def take(root: Path) -> dict[str, tuple[int, int, str]]:
        result = {}
        for path in [root, *root.rglob("*")]:
            info = path.lstat()
            content = path.read_bytes() if stat.S_ISREG(info.st_mode) else b""
            digest = hashlib.sha256(content).hexdigest()
            result[str(path)] = (info.st_mode, info.st_mtime_ns, digest)
        return result

    return take
