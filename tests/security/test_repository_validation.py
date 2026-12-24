"""Repository validation: borrowed objects, redirected .git, includes, ownership, swaps."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from changepulse.collectors import git as git_module
from changepulse.models import (
    GitError,
    NotARepositoryError,
    RepositoryChangedError,
    UnsafeRepositoryError,
    UnsupportedRepositoryError,
)
from changepulse.security.paths import ConfigEntry, inspect_repository
from tests.security.conftest import Lab, Snapshot


def _alternates(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        (repo / ".git/objects/info").mkdir(exist_ok=True)
        (repo / ".git/objects/info/alternates").write_text(f"{target}/.git/objects\n")

    return apply


def _commondir(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        (repo / ".git/commondir").write_text(f"{target}/.git\n")

    return apply


def _objects_link(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        shutil.rmtree(repo / ".git/objects")
        (repo / ".git/objects").symlink_to(target / ".git/objects")

    return apply


def _folder_links(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        for folder in (target / ".git/objects").iterdir():
            if len(folder.name) == 2:
                shutil.rmtree(repo / ".git/objects" / folder.name, ignore_errors=True)
                (repo / ".git/objects" / folder.name).symlink_to(folder)

    return apply


def _file_links(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        for file in (target / ".git/objects").glob("??/*"):
            link = repo / ".git/objects" / file.parent.name / file.name
            link.parent.mkdir(exist_ok=True)
            if not link.exists():
                link.symlink_to(file)

    return apply


def _dotgit_link(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        shutil.rmtree(repo / ".git")
        (repo / ".git").symlink_to(target / ".git")

    return apply


def _dotgit_file(target: Path) -> Callable[[Path], None]:
    def apply(repo: Path) -> None:
        shutil.rmtree(repo / ".git")
        (repo / ".git").write_text(f"gitdir: {target}/.git\n")

    return apply


@pytest.mark.parametrize(
    "attack",
    [
        _alternates,
        _commondir,
        _objects_link,
        _folder_links,
        _file_links,
        _dotgit_link,
        _dotgit_file,
    ],
)
def test_another_repository_cannot_be_reached(
    lab: Lab, attack: Callable[[Path], Callable[[Path], None]], snapshot: Snapshot
) -> None:
    victim, repo = lab.repo("victim"), lab.repo()
    lab.plain(victim, "commit", "-q", "--allow-empty", "-m", "private")
    secret = lab.shas(victim)[0]
    assert lab.plain(repo, "cat-file", "-e", secret, check=False).returncode != 0
    attack(victim)(repo)
    assert lab.plain(repo, "cat-file", "-e", secret).returncode == 0  # the attack works
    before = snapshot(repo)
    with pytest.raises(UnsafeRepositoryError):
        lab.open(repo)
    assert snapshot(repo) == before


def test_nested_alternates_are_refused(lab: Lab) -> None:
    victim, middle, repo = lab.repo("victim"), lab.repo("middle"), lab.repo()
    lab.plain(victim, "commit", "-q", "--allow-empty", "-m", "private")
    _alternates(victim)(middle)
    _alternates(middle)(repo)
    lab.plain(repo, "cat-file", "-e", lab.shas(victim)[0])
    with pytest.raises(UnsafeRepositoryError, match="borrows objects"):
        lab.open(repo)


def test_shared_clone_is_refused_and_empty_alternates_file_is_not(lab: Lab) -> None:
    source, shared = lab.repo("source"), lab.tmp / "shared"
    lab.plain(source, "clone", "-q", "--shared", str(source), str(shared))
    with pytest.raises(UnsafeRepositoryError, match=r"alternates.*self-contained"):
        lab.open(shared)
    (source / ".git/objects/info").mkdir(exist_ok=True)
    (source / ".git/objects/info/alternates").write_text("# nothing here\n\n")
    lab.open(source)


@pytest.mark.parametrize("place", ["config", "config.worktree"])
@pytest.mark.parametrize("header", ["[include]", '[includeIf "gitdir:**"]', "[INCLUDE]"])
def test_includes_are_refused_without_being_followed(lab: Lab, place: str, header: str) -> None:
    repo, fifo = lab.repo(), lab.tmp / "fifo"
    os.mkfifo(fifo)  # following the include would hang until the timeout
    if place == "config.worktree":
        lab.plain(repo, "config", "extensions.worktreeConfig", "true")
    with (repo / ".git" / place).open("a") as handle:
        handle.write(f"{header}\n\tpath = {fifo}\n")
    with pytest.raises(UnsafeRepositoryError, match="includes another file"):
        lab.open(repo)


def test_included_file_content_does_not_leak(lab: Lab) -> None:
    repo, secret = lab.repo(), lab.tmp / "secret.ini"
    secret.write_text("[core]\n\tbare = supersecretvalue\n")
    lab.plain(repo, "config", "include.path", str(secret))
    assert b"supersecretvalue" in lab.plain(repo, "rev-parse", "HEAD", check=False).stderr
    with pytest.raises(GitError) as caught:
        lab.open(repo)
    assert "supersecret" not in f"{caught.value!s}{vars(caught.value)}"


@pytest.mark.parametrize("text", ["supersecretvalue\n", "[core\nsupersecretvalue = 1\n"])
def test_malformed_config_is_refused_without_quoting_it(lab: Lab, text: str) -> None:
    repo = lab.repo()
    (repo / ".git/config").write_text(text)
    with pytest.raises(UnsafeRepositoryError) as caught:
        lab.open(repo)
    assert "supersecret" not in str(caught.value)


def test_linked_worktree_and_submodule_work(lab: Lab) -> None:
    repo, library = lab.repo(), lab.repo("library")
    tree = lab.tmp / "tree"
    lab.plain(repo, "worktree", "add", "-q", str(tree))
    opened = lab.open(tree)
    assert opened.layout.common_dir == repo / ".git"
    assert opened.resolve_ref("HEAD") == lab.shas(repo)[0]

    lab.plain(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
              str(library), "sub")  # fmt: skip
    assert lab.open(repo / "sub").resolve_ref("HEAD") == lab.shas(library)[0]


def test_worktree_of_a_bare_repository_works(lab: Lab) -> None:
    repo, bare, tree = lab.repo(), lab.tmp / "bare.git", lab.tmp / "tree"
    lab.plain(repo, "clone", "-q", "--bare", "--no-local", str(repo), str(bare))
    lab.plain(bare, "worktree", "add", "-q", str(tree))
    assert lab.open(tree).resolve_ref("HEAD") == lab.shas(repo)[0]
    with pytest.raises(NotARepositoryError):
        lab.open(bare)


def test_copied_worktree_link_is_refused(lab: Lab) -> None:
    """A .git file copied from a genuine worktree does not point back to the copy."""
    repo, tree, fake = lab.repo(), lab.tmp / "tree", lab.tmp / "fake"
    lab.plain(repo, "worktree", "add", "-q", str(tree))
    fake.mkdir()
    shutil.copy(tree / ".git", fake / ".git")
    with pytest.raises(UnsafeRepositoryError):
        lab.open(fake)


def test_core_worktree_elsewhere_is_refused(lab: Lab) -> None:
    repo = lab.repo()
    lab.plain(repo, "config", "core.worktree", str(lab.tmp))
    with pytest.raises(UnsafeRepositoryError, match=r"core\.worktree"):
        lab.open(repo)


@pytest.mark.parametrize("name", ["config", "HEAD", "refs", "packed-refs", "shallow"])
def test_symlinks_inside_the_git_folder_are_refused(lab: Lab, name: str) -> None:
    repo = lab.repo()
    item, moved = repo / ".git" / name, lab.tmp / "moved"
    if item.exists():
        item.rename(moved)
    else:
        moved.write_text("")
    item.symlink_to(moved)
    with pytest.raises(UnsafeRepositoryError, match="symbolic link"):
        lab.open(repo)


def test_symlinked_path_to_a_repository_is_resolved(lab: Lab) -> None:
    repo, link = lab.repo(), lab.tmp / "link"
    link.symlink_to(repo)
    assert lab.open(link).layout.root == repo


def test_another_owner_is_refused(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = lab.repo()
    lab.open(repo)
    real = os.lstat

    def lstat(path: str | Path) -> os.stat_result:
        info = real(path)
        if str(path) == str(repo / ".git/config"):
            values = list(info)
            values[4] = info.st_uid + 1
            return os.stat_result(values)
        return info

    monkeypatch.setattr("changepulse.security.paths.os.lstat", lstat)
    with pytest.raises(UnsafeRepositoryError, match="owned by another user"):
        lab.open(repo)


def test_git_ownership_check_still_applies(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """git's own check is a second guard: the runner must not switch it off."""
    repo = lab.repo()
    build = git_module._environment

    def other_owner(empty: Path, root: Path | None) -> dict[str, str]:
        return {**build(empty, root), "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}

    monkeypatch.setattr(git_module, "_environment", other_owner)
    with pytest.raises(UnsafeRepositoryError, match="another user"):
        lab.open(repo)


def test_ownership_change_after_opening_is_noticed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    opened = lab.open(repo)
    real = os.lstat

    def lstat(path: str | Path) -> os.stat_result:
        info = real(path)
        values = list(info)
        values[4] = info.st_uid + 1
        return os.stat_result(values)

    monkeypatch.setattr("changepulse.security.paths.os.lstat", lstat)
    with pytest.raises(RepositoryChangedError):
        opened.resolve_ref("HEAD")


def _swap_root(repo: Path, other: Path) -> None:
    repo.rename(repo.with_name("gone"))
    other.rename(repo)


def _swap_git(repo: Path, other: Path) -> None:
    (repo / ".git").rename(repo / "gone")
    (repo / ".git").symlink_to(other / ".git")


def _swap_objects(repo: Path, other: Path) -> None:
    (repo / ".git/objects").rename(repo / "gone")
    (repo / ".git/objects").symlink_to(other / ".git/objects")


def _add_alternates(repo: Path, other: Path) -> None:
    _alternates(other)(repo)


def _edit_config(repo: Path, other: Path) -> None:
    with (repo / ".git/config").open("a") as handle:
        handle.write(f"[include]\n\tpath = {other}/.git/config\n")


SWAPS = [_swap_root, _swap_git, _swap_objects, _add_alternates, _edit_config]


@pytest.mark.parametrize("swap", SWAPS)
def test_swap_between_calls_is_refused_before_git_runs(
    lab: Lab, swap: Callable[[Path, Path], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, other = lab.repo(), lab.repo("other")
    opened = lab.open(repo)
    swap(repo, other)

    started = []

    def record(*_: object, **__: object) -> tuple[int, bytes, bytes]:
        started.append(True)
        return 0, b"", b""

    monkeypatch.setattr(git_module, "_execute", record)
    with pytest.raises(GitError):
        opened.resolve_ref("HEAD")
    assert not started


@pytest.mark.parametrize("swap", SWAPS)
def test_swap_while_git_runs_discards_the_output(
    lab: Lab, swap: Callable[[Path, Path], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, other = lab.repo(), lab.repo("other")
    opened = lab.open(repo)
    execute = git_module._execute

    def swapping(*args: object, **kwargs: object) -> object:
        swap(repo, other)
        return execute(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(git_module, "_execute", swapping)
    with pytest.raises(RepositoryChangedError):
        opened.resolve_ref("HEAD")


def test_swap_during_validation_is_noticed(lab: Lab) -> None:
    repo, other = lab.repo(), lab.repo("other")

    def read_then_swap(_: Path) -> list[ConfigEntry]:
        _edit_config(repo, other)
        return []

    with pytest.raises(RepositoryChangedError):
        inspect_repository(repo, read_then_swap)


def test_unsupported_and_incomplete_repositories(lab: Lab) -> None:
    sha256 = lab.tmp / "sha256"
    lab.plain(lab.tmp, "init", "-q", "--object-format=sha256", str(sha256))
    with pytest.raises(UnsupportedRepositoryError, match="SHA-256"):
        lab.open(sha256)
    unknown = lab.repo()
    lab.plain(unknown, "config", "extensions.surprise", "true")
    with pytest.raises(UnsupportedRepositoryError, match="surprise"):
        lab.open(unknown)
    (lab.tmp / "plain").mkdir()
    for path in (lab.tmp / "plain", lab.tmp / "absent", unknown / ".git/config", unknown / ".git"):
        with pytest.raises(NotARepositoryError):
            lab.open(path)


def test_shallow_and_empty_repositories_open(lab: Lab) -> None:
    source, shallow, empty = lab.repo(), lab.tmp / "shallow", lab.tmp / "empty"
    lab.plain(source, "clone", "-q", "--depth=1", f"file://{source}", str(shallow))
    assert lab.open(shallow).layout.shallow
    assert not lab.open(source).layout.shallow
    lab.plain(lab.tmp, "init", "-q", str(empty))
    with pytest.raises(GitError) as caught:
        lab.open(empty).resolve_ref("HEAD")
    assert caught.value.code == "unknown_ref"
