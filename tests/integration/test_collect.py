"""Commit and changed-file collection against real repositories."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from changepulse.collectors import collect as collect_module
from changepulse.collectors.collect import Collected, collect
from changepulse.collectors.git import GitLimits
from changepulse.collectors.ranges import CommitRange, all_commits, new_commits, read_target
from changepulse.models import (
    FileStatus,
    GitOutputLimitError,
    IncompleteReason,
    RangeTooLargeError,
)
from tests.security.conftest import Lab

HEX_NAME = b"0123456789abcdef0123456789abcdef01234567"


def gather(lab: Lab, repo: Path, limits: GitLimits | None = None) -> Collected:
    opened = lab.open(repo, limits=limits)
    target = read_target(opened)
    assert target.tip is not None
    return collect(opened, all_commits(opened, target.tip))


def commit(lab: Lab, repo: Path, message: str, **env: str) -> str:
    lab.plain(repo, "add", "-A")
    lab.plain(repo, "commit", "-q", "--allow-empty", "--allow-empty-message", "-m", message,
              env=env)  # fmt: skip
    return lab.shas(repo)[0]


def test_commit_metadata(lab: Lab) -> None:
    repo = lab.repo()
    before = lab.shas(repo)[0]
    sha = commit(
        lab, repo, "Añade 日本語 🎉\n\nBody line\n\nSigned-off-by: X",
        GIT_AUTHOR_NAME="Zoë 'Z' <b>", GIT_AUTHOR_EMAIL="zoe@example.invalid",
        GIT_AUTHOR_DATE="2026-12-02T23:30:00+0530", GIT_COMMITTER_NAME="Bot",
        GIT_COMMITTER_DATE="2026-12-03T01:00:00-0800",
    )  # fmt: skip
    empty = commit(lab, repo, "")
    found = gather(lab, repo)
    assert [c.sha for c in found.commits] == lab.shas(repo)[::-1]
    assert found.commits[0].is_root
    one = next(c for c in found.commits if c.sha == sha)
    assert one.parents == (before,)
    assert one.subject == "Añade 日本語 🎉"
    assert one.body == "Añade 日本語 🎉\n\nBody line\n\nSigned-off-by: X\n"
    assert one.author.email == "zoe@example.invalid"
    assert one.committer.name == "Bot"
    assert one.author_date.utc.isoformat() == "2026-12-02T18:00:00+00:00"
    assert one.author_date.offset_minutes == 330
    assert one.committer_date.utc.isoformat() == "2026-12-03T09:00:00+00:00"
    assert one.committer_date.offset_minutes == -480
    assert next(c for c in found.commits if c.sha == empty).subject == ""
    assert found.warnings == ()


def test_text_that_is_not_utf8_is_kept_and_flagged(lab: Lab) -> None:
    repo = lab.repo()
    raw = lab.plain(repo, "cat-file", "commit", "HEAD").stdout.replace(b"commit 2", b"caf\xe9")
    sha = lab.plain(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=raw).stdout
    lab.plain(repo, "update-ref", "HEAD", sha.decode().strip())
    found = gather(lab, repo)
    assert found.commits[-1].subject == "caf\ufffd"
    assert found.commits[-1].message_lossy
    assert [w.code for w in found.warnings] == ["text_not_utf8"]


def test_every_kind_of_file_change(lab: Lab) -> None:
    repo = lab.repo()
    (repo / "moved.txt").write_text("".join(f"line {i}\n" for i in range(30)))
    (repo / "script.sh").write_text("echo\n")
    (repo / "image.bin").write_bytes(b"\0\1\2")
    (repo / "kind").write_text("text\n")
    commit(lab, repo, "prepare")
    (repo / "moved.txt").rename(repo / "renamed.txt")
    with (repo / "renamed.txt").open("a") as handle:
        handle.write("one more\n")
    (repo / "script.sh").chmod(0o755)
    (repo / "image.bin").write_bytes(b"\0\3\4")
    (repo / "kind").unlink()
    (repo / "kind").symlink_to("file.txt")
    (repo / "new0.txt").unlink()
    (repo / "file.txt").write_text("changed\nline\n")
    (repo / "added.txt").write_text("a\nb\n")
    # A repository must not be able to turn rename detection down.
    lab.plain(repo, "config", "diff.renameLimit", "1")
    lab.plain(repo, "config", "diff.renames", "false")
    sha = commit(lab, repo, "everything")

    changes = {f.path_display: f for f in gather(lab, repo).file_changes if f.sha == sha}
    facts = {p: (f.status, f.insertions, f.deletions) for p, f in changes.items()}
    assert facts == {
        "added.txt": (FileStatus.ADDED, 2, 0),
        "file.txt": (FileStatus.MODIFIED, 1, 2),
        "image.bin": (FileStatus.MODIFIED, None, None),
        "kind": (FileStatus.TYPE_CHANGED, 1, 1),
        "new0.txt": (FileStatus.DELETED, 0, 1),
        "renamed.txt": (FileStatus.RENAMED, 1, 0),
        "script.sh": (FileStatus.MODIFIED, 0, 0),
    }
    assert changes["renamed.txt"].old_path_bytes == b"moved.txt"
    assert changes["image.bin"].is_binary
    assert not changes["file.txt"].is_binary


def test_unusual_file_names_survive_exactly(lab: Lab) -> None:
    repo = lab.repo()
    names = [b"tab\there", b"new\nline", b"-leading-dash", b" spaces ", b'quo"te\\s', HEX_NAME,
             b"bad-\xff\xfe", "ünï-日本.txt".encode(), b":100644 100644 a b M", b"1\t2\tfake",
             b"esc\x1b[31m"]  # fmt: skip
    for name in names:
        (repo / os.fsdecode(name)).write_bytes(b"x\n")
    sha = commit(lab, repo, "names")
    (repo / "new\nline").rename(repo / "renamed\t\n")
    moved = commit(lab, repo, "move")
    found = gather(lab, repo)
    assert {f.path_bytes for f in found.file_changes if f.sha == sha} == set(names)
    (rename,) = [f for f in found.file_changes if f.sha == moved]
    assert (rename.old_path_bytes, rename.path_bytes) == (b"new\nline", b"renamed\t\n")


def test_merges_are_compared_with_the_first_parent(lab: Lab) -> None:
    repo = lab.repo()
    base = lab.shas(repo)[0]
    tips = []
    for name in ("one", "two"):
        lab.plain(repo, "checkout", "-q", "-b", name, base)
        (repo / f"{name}.txt").write_text(f"{name}\n")
        tips.append(commit(lab, repo, name))
    lab.plain(repo, "checkout", "-q", "main")
    (repo / "main.txt").write_text("main\n")
    first = commit(lab, repo, "main work")
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "octopus", "one", "two")
    found = gather(lab, repo)
    merge = found.commits[-1]
    assert merge.parents == (first, *tips)
    assert merge.is_merge
    assert {f.path_display for f in found.file_changes if f.sha == merge.sha} == {
        "one.txt",
        "two.txt",
    }
    assert found.warnings == ()


def test_batches_do_not_change_the_result(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = lab.repo()
    for i in range(5):
        (repo / f"b{i}").write_text("x\n" * i)
        commit(lab, repo, f"b{i}")
    whole = gather(lab, repo)
    monkeypatch.setattr(collect_module, "COMMIT_BATCH", 3)
    monkeypatch.setattr(collect_module, "FILE_BATCH", 2)
    assert gather(lab, repo) == whole


def test_oversized_batches_are_split(lab: Lab) -> None:
    repo = lab.repo()
    for i in range(4):
        commit(lab, repo, f"{i}\n\n" + "word " * 1000)
    found = gather(lab, repo, GitLimits(output_bytes=9_000))
    assert len(found.commits) == 7
    assert not any(c.incomplete for c in found.commits)
    with pytest.raises(GitOutputLimitError):
        gather(lab, repo, GitLimits(output_bytes=4_000))


def test_secrets_in_messages_are_removed(lab: Lab) -> None:
    repo = lab.repo()
    token = "ghp_" + "Q7" * 18
    sha = commit(lab, repo, f"Use {token}\n\npassword=hunter2pass")
    found = gather(lab, repo)
    last = found.commits[-1]
    assert token not in last.subject + last.body
    assert "hunter2pass" not in last.body
    assert [(w.code, w.details) for w in found.warnings] == [
        ("secrets_redacted", {"commits": [sha]})
    ]


# -- incomplete repositories ------------------------------------------------


def test_shallow_clone_keeps_true_parents_and_marks_the_boundary(lab: Lab) -> None:
    source, clone = lab.repo(), lab.tmp / "clone"
    tip, middle, root = lab.shas(source)
    lab.plain(source, "clone", "-q", "--depth=2", f"file://{source}", str(clone))
    found = gather(lab, clone)
    assert [c.sha for c in found.commits] == [middle, tip]
    assert found.commits[0].parents == (root,)
    assert found.commits[0].incomplete == (IncompleteReason.SHALLOW_BOUNDARY,)
    assert found.commits[1].incomplete == ()
    assert {f.sha for f in found.file_changes} == {tip}
    assert [(w.code, w.details["commits"]) for w in found.warnings] == [
        ("shallow_boundary", [middle])
    ]


def _partial(lab: Lab, source: Path, kind: str) -> Path:
    clone = lab.tmp / f"partial-{kind.replace(':', '-')}"
    lab.plain(source, "config", "uploadpack.allowFilter", "true")
    lab.plain(source, "clone", "-q", "--no-checkout", f"--filter={kind}", f"file://{source}",
              str(clone))  # fmt: skip
    return clone


def test_partial_clone_without_file_contents(lab: Lab) -> None:
    source = lab.repo()
    empty = commit(lab, source, "empty")
    clone = _partial(lab, source, "blob:none")
    found = gather(lab, clone)
    assert [c.sha for c in found.commits] == lab.shas(source)[::-1]
    lacking = [c.sha for c in found.commits if c.incomplete]
    assert lacking == [c.sha for c in found.commits if c.sha != empty]
    assert {f.path_display for f in found.file_changes} == {
        "file.txt", "new0.txt", "new1.txt", "new2.txt",
    }  # fmt: skip
    for change in found.file_changes:
        assert not change.stats_reliable
        assert not change.is_binary
        assert change.insertions is None
    assert [(w.code, w.details["commits"]) for w in found.warnings] == [
        ("line_counts_missing", lacking)
    ]


def test_partial_clone_without_folder_listings(lab: Lab) -> None:
    source = lab.repo()
    found = gather(lab, _partial(lab, source, "tree:0"))
    assert len(found.commits) == 3
    assert all(c.incomplete == (IncompleteReason.FILE_LIST_MISSING,) for c in found.commits)
    assert found.file_changes == ()


def test_only_the_affected_commit_is_incomplete(lab: Lab) -> None:
    repo = lab.repo()
    for i in range(6):
        (repo / f"n{i}").write_text(f"unique {i}\n")
        commit(lab, repo, f"n{i}")
    blob = lab.plain(repo, "rev-parse", "HEAD:n3").stdout.decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    assert (repo / "n3").exists()  # git would otherwise count the lines of this copy
    found = gather(lab, repo)
    assert [c.subject for c in found.commits if c.incomplete] == ["n3"]
    assert sum(f.stats_reliable for f in found.file_changes) == len(found.file_changes) - 1


# -- ranges -----------------------------------------------------------------

Plan = Callable[..., CommitRange]


@pytest.fixture
def plan(lab: Lab) -> Plan:
    def call(repo: Path, checkpoint: str | None, reported: set[str], limit: int = 100,
             since: str | None = None) -> CommitRange:  # fmt: skip
        opened = lab.open(repo)
        tip = read_target(opened).tip
        assert tip is not None
        return new_commits(opened, tip, checkpoint, reported, limit=limit, since=since)

    return call


def test_first_run_next_run_and_nothing_new(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    old = lab.shas(repo)
    first = plan(repo, None, set())
    assert first == CommitRange(None, tuple(old[::-1]))
    assert plan(repo, old[0], set(old)) == CommitRange(old[0], ())
    new = commit(lab, repo, "new")
    assert plan(repo, old[0], set(old)) == CommitRange(old[0], (new,))
    assert plan(repo, None, set(), since=old[1]).shas == (old[0], new)


def test_long_history_needs_a_starting_point(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    assert len(plan(repo, None, set(), limit=3).shas) == 3
    with pytest.raises(RangeTooLargeError):
        plan(repo, None, set(), limit=2)


def test_force_push(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    tip, middle, root = lab.shas(repo)
    lab.plain(repo, "commit", "-q", "--amend", "-m", "amended")
    amended = lab.shas(repo)[0]
    found = plan(repo, tip, {tip, middle, root})
    assert (found.from_sha, found.shas, found.unreachable) == (middle, (amended,), (tip,))
    assert [w.code for w in found.warnings] == ["history_rewritten"]


def test_reset_to_an_older_commit(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    tip, middle, root = lab.shas(repo)
    lab.plain(repo, "reset", "-q", "--hard", middle)
    found = plan(repo, tip, {tip, middle, root})
    assert (found.shas, found.unreachable) == ((), (tip,))
    # The commit comes back later: it was already reported, so it is not new.
    lab.plain(repo, "reset", "-q", "--hard", tip)
    assert plan(repo, middle, {tip, middle, root}).shas == ()


def test_checkpoint_that_no_longer_exists(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    tip, middle, root = lab.shas(repo)
    found = plan(repo, "f" * 40, {middle, root})
    assert (found.from_sha, found.shas) == (middle, (tip,))
    assert found.warnings[0].code == "history_rewritten"
    assert plan(repo, "f" * 40, set()).shas == (root, middle, tip)


def test_unrelated_history(lab: Lab, plan: Plan) -> None:
    repo = lab.repo()
    old = lab.shas(repo)
    lab.plain(repo, "checkout", "-q", "--orphan", "fresh")
    new = commit(lab, repo, "fresh start")
    found = plan(repo, old[0], set(old))
    assert found.shas == (new,)
    assert set(found.unreachable) == set(old)


def test_target_labels_detached_and_empty(lab: Lab) -> None:
    repo, empty = lab.repo(), lab.tmp / "empty"
    tip, middle, _ = lab.shas(repo)
    lab.plain(repo, "tag", "light", middle)
    lab.plain(repo, "tag", "-a", "v1.0", "-m", "x", tip)
    target = read_target(lab.open(repo))
    assert (target.ref_name, target.display_name, target.tip) == ("refs/heads/main", "main", tip)
    assert target.labels == {tip: ("main", "tag: v1.0"), middle: ("tag: light",)}
    lab.plain(repo, "checkout", "-q", "--detach", middle)
    assert read_target(lab.open(repo)).ref_name == f"HEAD@{middle}"
    lab.plain(lab.tmp, "init", "-q", str(empty))
    assert read_target(lab.open(empty)).tip is None
