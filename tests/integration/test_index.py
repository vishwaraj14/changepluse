"""The repository index, made from real repositories. The main check: an index that grew step by
step holds exactly what a new one does."""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from changeplus.analysis.parsing import parser_installed
from changeplus.config.paths import Paths, repo_key
from changeplus.config.permissions import set_code_access, set_history_access
from changeplus.config.settings import Settings, StorageMode
from changeplus.core import indexing
from changeplus.core.changes import analyze_commits
from changeplus.core.daily import DailyRequest, run_daily
from changeplus.core.history import list_reports, search
from changeplus.core.indexing import (
    IndexChange,
    IndexSearch,
    delete_index,
    index_state,
    refresh_index,
    search_index,
)
from changeplus.models import (
    CodeAccessRequiredError,
    ConfigError,
    HistoryUnavailableError,
    ReportNotFoundError,
    RunInProgressError,
    SetupRequiredError,
    StorageError,
)
from changeplus.reports.index import search_dict, search_markdown, state_markdown
from changeplus.reports.persist import repository_lock
from changeplus.storage.index import RepositoryIndex
from tests import synthetic
from tests.integration.test_activity import CODE, STORY
from tests.integration.test_cli import Shell, shell  # noqa: F401 - a fixture
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, Snapshot

needs_parser = pytest.mark.skipif(not parser_installed(), reason="needs code-intelligence")

_CONTENT = {
    "commits": "SELECT p.common_dir, sha, parents, author_name, author_email, author_date, subject,"
    " body, incomplete, code_state, tests_searched, tests_unread FROM index_commits c"
    " JOIN index_repositories p ON p.id = repo_id ORDER BY 1, 2",
    "files": "SELECT sha, seq, path, old_path, status, insertions, deletions, level, language,"
    " hunks, limitations FROM index_files JOIN index_commits c ON c.id = commit_id ORDER BY 1, 2",
    "symbols": "SELECT sha, file_seq, seq, name, kind, status, declaration_changed, old_first,"
    " old_last, new_first, new_last FROM index_symbols JOIN index_commits c ON c.id = commit_id"
    " ORDER BY 1, 2, 3",
    "tests": "SELECT sha, seq, path, confidence, changed_too, before, reasons FROM index_tests"
    " JOIN index_commits c ON c.id = commit_id ORDER BY 1, 2",
    "order": "SELECT name, tip, total, position, sha FROM index_refs r LEFT JOIN index_ref_commits"
    " ON ref_id = r.id LEFT JOIN index_commits c ON c.id = commit_id ORDER BY 1, 4",
    "reasons": "SELECT name, second, first, code, strong, text, details, linked FROM index_reasons"
    " JOIN index_refs r ON r.id = ref_id ORDER BY 1, 2, 3, 4, 6",
    "groups": "SELECT name, label, (SELECT group_concat(position) FROM index_group_commits"
    " WHERE group_id = g.id) FROM index_groups g JOIN index_refs r ON r.id = ref_id ORDER BY 1, 3",
}


def ask(paths: Paths, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(paths.database_file)) as db:
        return db.execute(sql).fetchall()


def content(paths: Paths) -> dict[str, list[tuple[object, ...]]]:
    return {name: ask(paths, sql) for name, sql in _CONTENT.items()}


class World:
    """One set of folders, and shorter names for what the tests do with them."""

    def __init__(self, lab: Lab) -> None:
        self.lab, self.paths = lab, lab.paths

    def allow(self, repo: Path, *, code: bool = True) -> None:
        self.paths.config_dir.mkdir(mode=0o700, exist_ok=True)
        set_history_access(self.paths.permissions_file, repo, allowed=True)
        set_code_access(self.paths.permissions_file, repo, allowed=code)

    def refresh(self, repo: Path, **options: bool) -> IndexChange:
        return refresh_index(repo, paths=self.paths, git=self.lab.git_path, **options)  # type: ignore[arg-type]

    def find(self, repo: Path, text: str, **options: object) -> IndexSearch:
        return search_index(repo, text, paths=self.paths, git=self.lab.git_path, **options)  # type: ignore[arg-type]

    def subjects(self, repo: Path, text: str, **options: object) -> list[str]:
        return [c.subject for c in self.find(repo, text, **options).commits]

    def same_as_new(self, repo: Path) -> None:
        """The index now, and after it is made again, are the same. So are the search results."""
        before = content(self.paths)
        assert self.refresh(repo, rebuild=True).rebuilt
        after = content(self.paths)
        for name in before:
            assert before[name] == after[name], name


@pytest.fixture
def world(lab: Lab) -> World:
    return World(lab)


@pytest.fixture
def small_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """So that few commits are enough to have several steps."""
    monkeypatch.setattr(indexing, "STEP", 4)
    monkeypatch.setattr(indexing, "CONTEXT", 4)


def shop(world: World, name: str = "shop") -> Path:
    repo = synthetic.build(world.lab, name)
    world.allow(repo)
    return repo


# -- a new index ----------------------------------------------------------------------------


@needs_parser
def test_a_new_index(world: World, snapshot: Snapshot) -> None:
    repo = shop(world)
    before = snapshot(repo)
    change = world.refresh(repo)
    assert snapshot(repo) == before
    assert (change.read, change.removed, change.rebuilt) == (9, 0, False)
    (branch,) = change.state.branches
    assert (branch.name, branch.indexed, branch.total, branch.fresh) == ("main", 9, 9, True)

    found: dict[str, set[tuple[object, ...]]] = {s.message: set() for s in synthetic.STEPS}
    for subject, *symbol in ask(
        world.paths, "SELECT subject, path, s.status, kind, name FROM index_symbols s"
        " JOIN index_files f ON f.commit_id = s.commit_id AND f.seq = file_seq"
        " JOIN index_commits c ON c.id = s.commit_id",
    ):  # fmt: skip
        found[str(subject)].add(tuple(symbol))
    assert found == synthetic.EXPECTED
    assert change.state.totals["symbols"] == sum(map(len, synthetic.EXPECTED.values()))


@needs_parser
def test_tests_and_groups_are_stored(world: World) -> None:
    repo = synthetic.build(world.lab, "story", STORY)
    world.allow(repo)
    world.refresh(repo)
    (added,) = world.find(repo, "Add token renewal").commits
    assert added.group is not None
    (renewed,) = world.find(repo, "Renew quietly").commits
    assert renewed.group == added.group
    assert {added.sha, renewed.sha} <= set(added.group.commits)
    assert [(t.path, t.confidence) for t in renewed.tests] == [("tests/test_token.py", "confirmed")]
    text = search_markdown(world.find(repo, "Renew quietly"))
    assert "related tests: tests/test\\_token.py" in text or "tests/test_token.py" in text
    assert "group: " in text


def test_no_source_text_is_stored(world: World) -> None:
    repo = synthetic.build(world.lab, "story", STORY)
    world.allow(repo)
    assert "SOURCE_MARKER" in CODE
    world.refresh(repo)
    for file in world.paths.data_dir.glob("changeplus.db*"):
        assert b"SOURCE_MARKER" not in file.read_bytes()


# -- continuing -----------------------------------------------------------------------------


def test_only_new_commits_are_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = shop(world)
    world.refresh(repo)
    asked: list[str] = []
    real = analyze_commits

    def spy(repository: object, shas: list[str]) -> object:
        asked.extend(shas)
        return real(repository, shas)  # type: ignore[arg-type]

    monkeypatch.setattr(indexing, "analyze_commits", spy)
    assert world.refresh(repo).read == 0
    assert asked == []
    (repo / "src/more.py").write_text("def more():\n    return 1\n")
    new = [commit(world.lab, repo, "Add more"), commit(world.lab, repo, "Nothing")]
    assert world.refresh(repo).read == 2
    assert asked == new
    world.same_as_new(repo)


def test_nothing_is_stored_twice(world: World) -> None:
    repo = shop(world)
    world.refresh(repo)
    before = content(world.paths)
    texts = ask(world.paths, "SELECT count(*) FROM index_text")
    for _ in range(3):
        world.refresh(repo)
    after = content(world.paths)
    assert after == before
    assert ask(world.paths, "SELECT count(*) FROM index_text") == texts == [(9,)]
    assert ask(world.paths, "SELECT sha FROM index_commits GROUP BY repo_id, sha"
               " HAVING count(*) > 1") == []  # fmt: skip


@pytest.mark.usefixtures("small_steps")
@pytest.mark.parametrize("size", [1, 2, 3, 5])
def test_growing_gives_the_same_as_a_new_index(world: World, size: int) -> None:
    """Any number of commits at a time, over the borders of the steps."""
    steps = (*synthetic.STEPS, *STORY[1:])
    repo = synthetic.build(world.lab, "both", steps)
    world.allow(repo)
    shas = world.lab.shas(repo)[::-1]
    for end in [*range(size, len(shas), size), len(shas)]:
        world.lab.plain(repo, "reset", "-q", "--hard", shas[end - 1])
        world.refresh(repo)
    (branch,) = index_state(repo, paths=world.paths, git=world.lab.git_path).branches
    assert branch.indexed == len(shas)
    world.same_as_new(repo)


@pytest.mark.usefixtures("small_steps")
def test_merges(world: World) -> None:
    lab, repo = world.lab, shop(world)
    world.refresh(repo)
    lab.plain(repo, "checkout", "-q", "-b", "side", "HEAD~4")
    for n in range(3):
        (repo / f"side{n}.py").write_text(f"def side{n}():\n    return {n}\n")
        commit(lab, repo, f"Side {n}")
    lab.plain(repo, "checkout", "-q", "main")
    commit(lab, repo, "Meanwhile")
    world.refresh(repo)
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    assert world.refresh(repo).read == 4
    commit(lab, repo, "After")
    world.refresh(repo)
    world.same_as_new(repo)
    order = [r[0] for r in ask(
        world.paths, "SELECT subject FROM index_ref_commits JOIN index_commits c"
        " ON c.id = commit_id ORDER BY position"
    )]  # fmt: skip
    assert order[-6:] == ["Meanwhile", "Side 0", "Side 1", "Side 2", "Merge side", "After"]

    # A pull that merges the other way round changes the order, not only its end.
    lab.plain(repo, "checkout", "-q", "side")
    commit(lab, repo, "Alone")
    lab.plain(repo, "merge", "-q", "-m", "Merge main", "main")
    lab.plain(repo, "branch", "-f", "main", "side")
    lab.plain(repo, "checkout", "-q", "main")
    world.refresh(repo)
    world.same_as_new(repo)


# -- files ----------------------------------------------------------------------------------


def test_renamed_and_deleted_files(world: World) -> None:
    repo = shop(world)
    world.refresh(repo)
    (moved,) = world.find(repo, "Move the login rules").commits
    assert world.subjects(repo, "auth/rules.py", where="files") == [
        "Move the login rules", "Add authentication validation",
    ]  # fmt: skip
    found = world.find(repo, "auth/rules.py", where="files").commits[0]
    assert found.sha == moved.sha
    assert [(f.path, f.old_path, f.status) for f in found.files] == [
        ("src/auth/validation.py", "src/auth/rules.py", "R")
    ]
    deleted = world.find(repo, "legacy.py", where="files")
    assert [(c.subject, c.files[0].status) for c in deleted.commits] == [
        ("Remove old code", "D"), ("Start the shop", "A"),
    ]  # fmt: skip
    assert "legacy.py (deleted)" in search_markdown(deleted)
    if parser_installed():
        (gone, _) = world.find(repo, "old", where="symbols").commits
        assert [(s.name, s.status) for s in gone.symbols] == [("old", "removed")]


# -- branches -------------------------------------------------------------------------------


@pytest.mark.usefixtures("small_steps")
def test_changed_branches(world: World) -> None:
    """New branch, amended commit, reset, rebase, and a deleted branch."""
    lab, repo = world.lab, shop(world)
    world.refresh(repo)
    lab.plain(repo, "checkout", "-q", "-b", "feature")
    (repo / "feature.py").write_text("def feature():\n    return 1\n")
    commit(lab, repo, "Start the feature")
    with pytest.raises(ReportNotFoundError, match="feature is not in the index"):
        world.find(repo, "feature")
    change = world.refresh(repo)
    assert change.read == 1, "what the branches share is not read again"
    assert {(b.name, b.indexed, b.current) for b in change.state.branches} == {
        ("main", 9, False), ("feature", 10, True),
    }  # fmt: skip
    assert world.subjects(repo, "feature") == ["Start the feature"]

    lab.plain(repo, "commit", "-q", "--amend", "-m", "Begin the feature")
    change = world.refresh(repo)
    assert (change.read, change.removed) == (1, 1)
    assert world.subjects(repo, "feature") == ["Begin the feature"]
    assert world.subjects(repo, "Start") == ["Start the shop"]

    lab.plain(repo, "checkout", "-q", "main")
    assert world.subjects(repo, "feature") == [], "each branch has its own commits"
    assert world.subjects(repo, "feature", every_branch=True) == ["Begin the feature"]
    lab.plain(repo, "reset", "-q", "--hard", "HEAD~2")
    commit(lab, repo, "Another way")
    state = index_state(repo, paths=world.paths, git=lab.git_path)
    assert {b.name: b.behind for b in state.branches} == {"main": None, "feature": 0}
    assert "the history was changed" in state_markdown(state)
    world.refresh(repo)
    assert world.subjects(repo, "Another") == ["Another way"]
    assert world.subjects(repo, "legacy.py") == ["Start the shop"]
    lab.plain(repo, "reset", "-q", "--hard", "HEAD~3")  # nothing new, only fewer
    assert world.refresh(repo).read == 0

    lab.plain(repo, "checkout", "-q", "feature")
    lab.plain(repo, "rebase", "-q", "main")
    world.refresh(repo)
    world.same_as_new(repo)

    lab.plain(repo, "checkout", "-q", "main")
    lab.plain(repo, "branch", "-q", "-D", "feature")
    assert index_state(repo, paths=world.paths, git=lab.git_path).branches[0].gone
    change = world.refresh(repo)
    assert [b.name for b in change.state.branches] == ["main"]
    assert change.removed > 0
    assert world.subjects(repo, "feature", every_branch=True) == []
    world.same_as_new(repo)


def test_every_branch(world: World) -> None:
    lab, repo = world.lab, shop(world)
    lab.plain(repo, "branch", "old", "HEAD~3")
    lab.plain(repo, "checkout", "-q", "--orphan", "docs")
    lab.plain(repo, "rm", "-rfq", ".")
    commit(lab, repo, "Only documentation")
    lab.plain(repo, "checkout", "-q", "main")
    change = world.refresh(repo, every_branch=True)
    assert change.read == 10
    assert {b.name: b.indexed for b in change.state.branches} == {"main": 9, "old": 6, "docs": 1}
    assert world.subjects(repo, "documentation") == []
    assert len(world.find(repo, "Start", every_branch=True).commits) == 1, "listed once"
    world.same_as_new(repo)


def test_worktrees_share_commits_but_not_branches(world: World) -> None:
    lab, repo = world.lab, shop(world)
    world.refresh(repo)
    linked, loose = lab.tmp / "linked", lab.tmp / "loose"
    lab.plain(repo, "worktree", "add", "-q", "-b", "wip", str(linked))
    lab.plain(repo, "worktree", "add", "-q", "--detach", str(loose), "HEAD~2")
    commit(lab, linked, "Work in progress")
    with pytest.raises(SetupRequiredError):
        world.refresh(linked)
    for tree in (linked, loose):
        world.allow(tree)
    assert world.refresh(linked).read == 1
    assert world.refresh(loose).read == 0
    assert world.subjects(linked, "progress") == ["Work in progress"]
    assert world.subjects(repo, "progress") == []
    assert world.subjects(loose, "Remove") == []
    assert ask(world.paths, "SELECT count(*) FROM index_repositories") == [(1,)]
    world.refresh(repo)  # does not forget what the other worktree has checked out
    assert len(ask(world.paths, "SELECT 1 FROM index_refs WHERE name LIKE 'HEAD@%'")) == 1
    commit(lab, loose, "Loose end")
    world.refresh(loose)
    assert len(ask(world.paths, "SELECT 1 FROM index_refs WHERE name LIKE 'HEAD@%'")) == 1
    world.same_as_new(loose)

    lab.plain(repo, "worktree", "remove", "--force", str(loose))
    world.refresh(repo)
    assert ask(world.paths, "SELECT 1 FROM index_refs WHERE name LIKE 'HEAD@%'") == []


def test_several_repositories(world: World) -> None:
    lab = world.lab
    one, two = shop(world, "one"), lab.repo("two")
    world.allow(two)
    copy = lab.tmp / "copy"
    lab.plain(lab.tmp, "clone", "-q", str(one), str(copy))
    world.allow(copy)
    for repo, count in ((one, 9), (two, 3), (copy, 9)):
        assert world.refresh(repo).read == count
    assert ask(world.paths, "SELECT count(*) FROM index_repositories") == [(3,)]
    assert world.subjects(one, "commit 1") == []
    assert world.subjects(two, "commit 1") == ["commit 1"]
    commit(lab, copy, "Only in the copy")
    world.refresh(copy)
    assert world.subjects(one, "copy") == []
    kept = [r for r in content(world.paths)["commits"] if "two" not in str(r[0])]
    assert delete_index(two, paths=world.paths, git=lab.git_path) == "two"
    assert content(world.paths)["commits"] == kept
    with pytest.raises(ReportNotFoundError):
        world.find(two, "commit")
    assert world.subjects(copy, "copy") == ["Only in the copy"]


def test_another_repository_at_the_same_place(world: World) -> None:
    repo = shop(world)
    world.refresh(repo)
    repo.rename(world.lab.tmp / "moved")
    world.lab.repo("other").rename(repo)
    assert world.refresh(repo).read == 3
    assert world.subjects(repo, "shop") == []
    world.same_as_new(repo)


def test_an_empty_repository_and_an_empty_branch(world: World) -> None:
    repo = world.lab.tmp / "empty"
    repo.mkdir()
    world.lab.plain(repo, "init", "-q")
    world.allow(repo)
    assert world.refresh(repo).state.branches == ()
    assert "no commits yet" in state_markdown(world.refresh(repo).state)


def test_a_shallow_clone_that_is_completed(world: World) -> None:
    lab, repo = world.lab, shop(world)
    clone = lab.tmp / "clone"
    lab.plain(lab.tmp, "clone", "-q", "--depth", "3", f"file://{repo}", str(clone))
    world.allow(clone)
    assert world.refresh(clone).read == 3
    lab.plain(clone, "fetch", "-q", "--unshallow", f"file://{repo}")
    assert world.refresh(clone).read == 7, "the commit at the cut is read again"
    world.same_as_new(clone)


# -- interruptions --------------------------------------------------------------------------


@pytest.mark.usefixtures("small_steps")
@pytest.mark.parametrize("after", [0, 1, 2])
def test_an_interrupted_index_continues(
    world: World, monkeypatch: pytest.MonkeyPatch, after: int
) -> None:
    repo = shop(world)
    steps = iter(range(100))
    real = RepositoryIndex.add_reasons

    def stop(*args: object) -> None:
        if next(steps) == after:
            raise KeyboardInterrupt
        real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(RepositoryIndex, "add_reasons", stop)
    with pytest.raises(KeyboardInterrupt):
        world.refresh(repo)
    monkeypatch.setattr(RepositoryIndex, "add_reasons", real)
    (branch,) = index_state(repo, paths=world.paths, git=world.lab.git_path).branches
    assert (branch.indexed, branch.total, branch.fresh) == (4 * after, 9, False)
    result = world.find(repo, "Start")
    assert len(result.commits) == min(after, 1), "what is finished can be searched"
    assert f"unfinished: {4 * after} of 9" in search_markdown(result)
    assert world.refresh(repo).read == 9 - 4 * after
    world.same_as_new(repo)


_KILLED = """
import os, signal, sys
from pathlib import Path
from changeplus.config.paths import Paths, repo_key
from changeplus.core import indexing
indexing.STEP = indexing.CONTEXT = 4
def progress(_branch, done, _total):
    if done == 8:
        os.kill(os.getpid(), signal.SIGKILL)
config, data, repo, git = map(Path, sys.argv[1:])
indexing.refresh_index(repo, paths=Paths(config, data), git=git, progress=progress)
"""


@pytest.mark.usefixtures("small_steps")
def test_a_killed_index_continues(world: World) -> None:
    repo, paths = shop(world), world.paths
    run_daily(DailyRequest(repo), paths=paths, git=world.lab.git_path)
    done = subprocess.run(
        [sys.executable, "-c", _KILLED, paths.config_dir, paths.data_dir, repo, world.lab.git_path],
        check=False, timeout=60,
    )  # fmt: skip
    assert done.returncode == -signal.SIGKILL
    assert ask(paths, "PRAGMA integrity_check") == [("ok",)]
    assert ask(paths, "PRAGMA foreign_key_check") == []
    assert world.refresh(repo).read == 1
    world.same_as_new(repo)
    assert len(list_reports(repo, paths=paths, settings=Settings(), git=world.lab.git_path)) == 1


@pytest.mark.usefixtures("small_steps")
def test_an_interrupted_change_of_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = shop(world)
    world.refresh(repo)
    world.lab.plain(repo, "reset", "-q", "--hard", "HEAD~6")
    for n in range(7):
        commit(world.lab, repo, f"New {n}")

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        refresh_index(repo, paths=world.paths, git=world.lab.git_path, progress=stop)
    world.refresh(repo)
    world.same_as_new(repo)


def test_one_refresh_at_a_time(world: World) -> None:
    repo = shop(world)
    key = repo_key(str(repo / ".git"))
    with repository_lock(world.paths, f"index-{key}"), pytest.raises(RunInProgressError):
        world.refresh(repo)
    world.refresh(repo)


# -- permissions ----------------------------------------------------------------------------


def test_without_permission(world: World) -> None:
    repo = synthetic.build(world.lab)
    with pytest.raises(SetupRequiredError):
        world.refresh(repo)
    assert not world.paths.database_file.exists()


@needs_parser
def test_source_code_is_read_only_with_permission(world: World) -> None:
    repo = synthetic.build(world.lab)
    world.allow(repo, code=False)
    change = world.refresh(repo)
    assert change.state.totals["symbols"] == change.state.totals["tests"] == 0
    assert "changeplus init --code" in state_markdown(change.state)
    assert ask(world.paths, "SELECT 1 FROM index_files WHERE hunks <> '[]'") == []
    assert world.subjects(repo, "Session.refresh") == []

    world.allow(repo)
    world.lab.plain(repo, "branch", "other")
    assert world.refresh(repo).read == 9
    assert world.subjects(repo, "Session.refresh")[0] == "Fix session refresh"
    world.same_as_new(repo)

    # Withdrawn: names from the code stay stored, but are not used or shown.
    world.allow(repo, code=False)
    result = world.find(repo, "session")
    assert result.commits
    assert all(not c.symbols and not c.tests and c.group is None for c in result.commits)
    assert "Session" not in json.dumps(search_dict(world.find(repo, "expiry")))
    assert world.subjects(repo, "Session.refresh") == []
    with pytest.raises(CodeAccessRequiredError):
        world.find(repo, "refresh", where="symbols")
    world.refresh(repo, rebuild=True)
    assert ask(world.paths, "SELECT 1 FROM index_symbols") == []


@needs_parser
def test_permission_given_later_updates_every_branch(world: World) -> None:
    repo = synthetic.build(world.lab)
    world.allow(repo, code=False)
    world.lab.plain(repo, "branch", "older", "HEAD~2")
    world.refresh(repo, every_branch=True)
    world.allow(repo)
    world.refresh(repo)
    state = index_state(repo, paths=world.paths, git=world.lab.git_path)
    assert all(b.fresh for b in state.branches)
    assert state.totals["without_code"] == 0
    world.same_as_new(repo)


@needs_parser
def test_parsers_installed_later(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = shop(world)
    for module in ("changeplus.core.indexing", "changeplus.core.changes"):
        monkeypatch.setattr(f"{module}.parser_installed", lambda: False)
    change = world.refresh(repo)
    assert "code-intelligence" in state_markdown(change.state)
    for module in ("changeplus.core.indexing", "changeplus.core.changes"):
        monkeypatch.setattr(f"{module}.parser_installed", lambda: True)
    world.refresh(repo)
    assert world.subjects(repo, "Session.refresh")
    world.same_as_new(repo)


# -- search ---------------------------------------------------------------------------------


def test_search(world: World) -> None:
    repo = shop(world)
    world.refresh(repo)
    find: Callable[..., list[str]] = lambda *a, **k: world.subjects(repo, *a, **k)  # noqa: E731
    assert find("ADD valid") == ["Add authentication validation"], "every word, in any order"
    assert find("valid add nonsense") == []
    assert find("tw pri") == ["Show prices with two decimals"], "also short parts of words"
    assert "Update login tests" in find("t_l")
    assert find("Upda%tests") == []
    assert find("add", author="Lin") == ["Add a badge"]
    assert find("a", limit=2) == ["Remove old code", "Move the login rules"]
    assert find("a", since=date(2026, 12, 2)) == []
    assert len(find("a", until=date(2026, 12, 1), limit=100)) == 9
    sha = world.lab.shas(repo)[0]
    assert find(sha[:9].upper()) == find(sha) == ["Remove old code"]
    assert find(".jsx", where="files") == ["Add a badge"]
    assert find("badge", where="message") == ["Add a badge"]
    for hostile in ('"', '""" OR message',
                    "%", "!", "a* NOT b", "{paths} : x", "'; DROP", "\0"):
        assert find(hostile) == [], hostile
    with pytest.raises(ConfigError):
        find("  ")


def test_both_ways_to_search_agree(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where SQLite has no text search, every row is looked at instead."""
    repo = shop(world)
    world.refresh(repo)
    words = ("add", "session", "Fix session", "src/auth", "cart.ts", "Cart.total", "login tests",
             "legacy", "zz", "th", "README")  # fmt: skip
    fast = {w: world.find(repo, w).commits for w in words}
    monkeypatch.setattr(RepositoryIndex, "_works", lambda _: False)
    assert {w: world.find(repo, w).commits for w in words} == fast
    commit(world.lab, repo, "One more")
    with pytest.raises(StorageError, match="FTS5"):  # the search table could not follow
        world.refresh(repo)
    assert "1 new commit" in search_markdown(world.find(repo, "add"))


def test_text_search_that_becomes_available(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = shop(world)
    monkeypatch.setattr(RepositoryIndex, "prepare_text_search", lambda _: None)
    world.refresh(repo)
    assert world.subjects(repo, "badge") == ["Add a badge"]
    monkeypatch.undo()
    world.refresh(repo)
    matches = "SELECT count(*) FROM index_text WHERE index_text MATCH 'badge'"
    assert ask(world.paths, matches) == [(1,)]
    world.same_as_new(repo)
    assert ask(world.paths, matches) == [(1,)]


# -- reports and other commands -------------------------------------------------------------


def test_reports_are_not_affected(world: World) -> None:
    lab, repo = world.lab, shop(world)
    settings = Settings()
    first = run_daily(DailyRequest(repo), paths=world.paths, git=lab.git_path)
    tables = ("repositories", "runs", "commits", "file_changes", "ref_commits", "checkpoints")

    def reports() -> list[object]:
        files = {p: p.read_bytes() for p in world.paths.reports_dir.rglob("*") if p.is_file()}
        return [files, *(ask(world.paths, f"SELECT * FROM {t}") for t in tables)]  # noqa: S608

    before = reports()
    commit(lab, repo, "Not reported yet")
    world.refresh(repo)
    world.refresh(repo, rebuild=True)
    delete_index(repo, paths=world.paths, git=lab.git_path)
    world.refresh(repo)
    assert reports() == before
    result = search(repo, "reported", paths=world.paths, settings=settings, git=lab.git_path)
    assert result.found == (), "the index does not add to what was reported"
    second = run_daily(DailyRequest(repo), paths=world.paths, git=lab.git_path)
    assert (len(first.snapshot.commits), len(second.snapshot.commits)) == (9, 1)


def test_an_index_of_an_older_format_is_made_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = shop(world)
    world.refresh(repo)
    monkeypatch.setattr(indexing, "FORMAT", indexing.FORMAT + 1)
    change = world.refresh(repo)
    assert (change.rebuilt, change.read) == (True, 9)
    assert not world.refresh(repo).rebuilt


def test_storage_that_is_turned_off(world: World) -> None:
    repo = shop(world)
    off = Settings(storage=StorageMode.NONE)
    with pytest.raises(HistoryUnavailableError):
        refresh_index(repo, paths=world.paths, settings=off, git=world.lab.git_path)
    assert not world.paths.database_file.exists()


def test_the_commands(lab: Lab, shell: Shell) -> None:  # noqa: F811
    repo, other = synthetic.build(lab), lab.repo("other")
    shell("init", "--yes", "--code", "--repo", repo, "--repo", other)
    where = ("--repo", repo)
    assert "changeplus index" in shell("index", "--status", *where, exit_code=1).stderr
    assert "changeplus index" in shell("search", "x", "--indexed", *where, exit_code=1).stderr
    out = shell("index", *where).stdout
    assert "**main** (checked out): 9 commits, up to date" in out
    assert "Updated: 9 commits read." in out
    assert "Made again: 9 commits read." in shell("index", "--rebuild", *where).stdout
    found = shell("search", "session", "--indexed", *where)
    assert "Fix session refresh" in found.stdout
    assert "Searched the index of main (9 commits)." in found.stdout
    data = shell.json("search", "badge", "--indexed", "--in", "message", *where)
    assert data["results"][0]["kind"] == "index_search"
    assert [c["subject"] for c in data["results"][0]["commits"]] == ["Add a badge"]
    everything = shell.json("index", "--all")["results"]
    assert {r["repository"]: r["commits_read"] for r in everything} == {"shop": 0, "other": 3}
    assert "Removed from the index: other" in shell("index", "--delete", "--repo", other).stdout

    # Without --indexed, search is what it was: it knows what daily reports stored, and only that.
    assert "changeplus daily" in shell("search", "session", *where, exit_code=1).stderr
    shell("daily", *where)
    old = shell.json("search", "session", *where)["results"][0]
    assert (old["kind"], old["stored_commits"]) == ("search", 9)
    shell("search", "x", "--in", "files", *where, exit_code=1)
    shell("index", "--status", "--delete", *where, exit_code=1)
    shell("index", "--status", "--rebuild", *where, exit_code=1)

    shell("init", "--revoke", *where)
    for args in (["index"], ["index", "--status"], ["search", "x", "--indexed"]):
        assert "changeplus init" in shell(*args, *where, exit_code=1).stderr
    shell("index", "--delete", *where)  # possible without access


def test_backup_and_restore_commands(lab: Lab, shell: Shell) -> None:  # noqa: F811
    assert "no database" in shell("backup", exit_code=1).stderr
    repo = lab.repo()
    where = ("--repo", repo)
    shell("init", "--yes", *where)
    shell("daily", *where)
    saved = Path(shell("backup").stdout.split("Saved: ")[1].strip().replace("\n", ""))
    assert saved.is_file()
    commit(lab, repo, "Later")
    shell("daily", *where)
    shell("index", *where)
    assert len(shell("report", "--list", *where).stdout.splitlines()) == 2
    assert "nobody can answer" in shell("backup", "--restore", saved.name, exit_code=1).stderr
    shell("backup", "--restore", "../changeplus.db", "--yes", exit_code=1)
    assert "The database from before: " in shell("backup", "--restore", saved.name, "--yes").stdout
    assert len(shell("report", "--list", *where).stdout.splitlines()) == 1
    shell("index", "--status", *where, exit_code=1)
    assert "Later" in shell("daily", *where).stdout, "it is new again for the restored history"
    assert len(shell("backup", "--list").stdout.splitlines()) == 2
    assert os.access(saved, os.R_OK)
