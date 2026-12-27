"""Repository access is granted only by a well-formed file that only the user can write."""

from __future__ import annotations

from pathlib import Path

import pytest

from changepulse.config.permissions import (
    code_access_granted,
    granted_repositories,
    history_access_granted,
    set_code_access,
    set_history_access,
)
from changepulse.models import ConfigError

ROOT = Path("/work/project")


def write(tmp: Path, text: str, mode: int = 0o600) -> Path:
    file = tmp / "permissions.toml"
    file.write_text(text)
    file.chmod(mode)
    return file


def entry(value: str, path: Path = ROOT) -> str:
    return f"version = 1\n[repositories.'{path}']\nhistory = {value}\n"


def test_default_is_not_granted(tmp_path: Path) -> None:
    assert not history_access_granted(tmp_path / "absent", ROOT)
    assert not history_access_granted(write(tmp_path, "version = 1\n"), ROOT)


def test_grant_is_exact(tmp_path: Path) -> None:
    file = write(tmp_path, entry("true"))
    assert history_access_granted(file, ROOT)
    for other in (ROOT.parent, ROOT / "sub", Path("/work/project2")):
        assert not history_access_granted(file, other)
    assert not history_access_granted(write(tmp_path, entry("false")), ROOT)


@pytest.mark.parametrize(
    "text",
    ["", "version = 2\n", "version = 1\nallow_all = true\n", "version = 1\nrepositories = 1\n",
     entry("'yes'"), entry("1"), "not toml"],
)  # fmt: skip
def test_malformed_file_is_an_error(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        history_access_granted(write(tmp_path, text), ROOT)


def test_untrusted_file_is_an_error(tmp_path: Path) -> None:
    for mode in (0o620, 0o602):
        with pytest.raises(ConfigError, match="another user"):
            history_access_granted(write(tmp_path, entry("true"), mode), ROOT)
    real = write(tmp_path, entry("true"))
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="not a regular file"):
        history_access_granted(link, ROOT)


def test_granting_and_withdrawing_keeps_other_entries(tmp_path: Path) -> None:
    file = tmp_path / "permissions.toml"
    odd = Path('/work/a "quoted" \\ päth')
    assert set_history_access(file, ROOT, allowed=True)
    assert set_history_access(file, odd, allowed=True)
    assert not set_history_access(file, odd, allowed=True)
    assert file.stat().st_mode & 0o777 == 0o600
    assert granted_repositories(file) == sorted([ROOT, odd])
    assert set_history_access(file, ROOT, allowed=False)
    assert granted_repositories(file) == [odd]
    assert not set_history_access(file, ROOT, allowed=False)
    assert [p.name for p in tmp_path.iterdir()] == ["permissions.toml"]


@pytest.mark.parametrize("text", ["version = 2\n", entry("true") + "extra = 1\n", "not toml"])
def test_a_file_that_is_not_understood_is_never_rewritten(tmp_path: Path, text: str) -> None:
    file = write(tmp_path, text)
    with pytest.raises(ConfigError):
        set_history_access(file, Path("/work/new"), allowed=True)
    assert file.read_text() == text


def test_unprintable_path_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        set_history_access(tmp_path / "p.toml", Path("/work/a\nb"), allowed=True)


def test_source_code_is_a_separate_permission(tmp_path: Path) -> None:
    file = write(tmp_path, entry("true"))  # written by 0.1.0
    assert history_access_granted(file, ROOT)
    assert not code_access_granted(file, ROOT)
    assert not code_access_granted(write(tmp_path, entry("false") + "code = true\n"), ROOT)
    with pytest.raises(ConfigError):
        code_access_granted(write(tmp_path, entry("true") + "code = 1\n"), ROOT)


def test_granting_and_withdrawing_source_code(tmp_path: Path) -> None:
    file, other = tmp_path / "permissions.toml", Path("/work/other")
    with pytest.raises(ConfigError, match="history access first"):
        set_code_access(file, ROOT, allowed=True)
    for root in (ROOT, other):
        assert set_history_access(file, root, allowed=True)
    assert set_code_access(file, ROOT, allowed=True)
    assert not set_code_access(file, ROOT, allowed=True)
    assert not set_history_access(file, ROOT, allowed=True)  # keeps source code access
    assert (code_access_granted(file, ROOT), code_access_granted(file, other)) == (True, False)
    assert set_code_access(file, ROOT, allowed=False)
    assert history_access_granted(file, ROOT)
    # Withdrawing everything and allowing history again does not bring source code back.
    set_code_access(file, ROOT, allowed=True)
    set_history_access(file, ROOT, allowed=False)
    set_history_access(file, ROOT, allowed=True)
    assert not code_access_granted(file, ROOT)
