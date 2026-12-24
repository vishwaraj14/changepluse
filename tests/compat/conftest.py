"""Fixtures for the git behaviour tests. Git binaries come from CHANGEPULSE_TEST_GIT (os.pathsep-separated).

Without that variable every test here is skipped (empty parameter set).
Evidence records go to the file named by CHANGEPULSE_GIT_EVIDENCE, if set.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.compat.harness import Fixture, GitBin, build_fixture, discover_git_bins

_BINS = discover_git_bins()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "git_bin" in metafunc.fixturenames:
        metafunc.parametrize("git_bin", _BINS, ids=[b.label for b in _BINS])


@pytest.fixture(scope="session")
def all_git_bins() -> list[GitBin]:
    return _BINS


@pytest.fixture(scope="session")
def evidence() -> str | None:
    return os.environ.get("CHANGEPULSE_GIT_EVIDENCE")


@pytest.fixture(scope="session")
def fixture_for(tmp_path_factory: pytest.TempPathFactory) -> Callable[[GitBin], Fixture]:
    """Build the fixture repository once per git binary, with that binary."""
    cache: dict[str, Fixture] = {}

    def get(git: GitBin) -> Fixture:
        if git.path not in cache:
            root = tmp_path_factory.mktemp(f"fixture-{git.label}")
            home = root / "home"
            home.mkdir()
            cache[git.path] = build_fixture(git, root / "repo", home)
        return cache[git.path]

    return get


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def hooks_dir(tmp_path: Path) -> Path:
    d = tmp_path / "empty-hooks"
    d.mkdir()
    return d
