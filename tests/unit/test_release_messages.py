"""Sorting commits by what their authors wrote, and nothing else."""

from __future__ import annotations

from dataclasses import replace

import pytest

from changepulse.analysis.messages import Sorted, co_authors, sort_commits
from changepulse.core.release_model import Section
from changepulse.models import Commit
from tests.conftest import CommitFactory, sha_for


def place(commits: list[Commit]) -> dict[str, Sorted]:
    return sort_commits(commits, {})


@pytest.mark.parametrize(
    ("subject", "section"),
    [
        ("feat: a", Section.FEATURES), ("feat(cart): a", Section.FEATURES),
        ("FIX: a", Section.FIXES), ("perf: a", Section.IMPROVEMENTS),
        ("docs: a", Section.INTERNAL), ("chore(deps): a", Section.INTERNAL),
        ("feat!: a", Section.BREAKING), ("chore(api)!: a", Section.BREAKING),
        ("Fix the login", Section.UNCLASSIFIED), ("Add a page", Section.UNCLASSIFIED),
        ("wip: a", Section.UNCLASSIFIED), ("feature: a", Section.UNCLASSIFIED),
        ("feat a", Section.UNCLASSIFIED), ("feat:", Section.UNCLASSIFIED),
        ("breaking the build", Section.UNCLASSIFIED), ("", Section.UNCLASSIFIED),
    ],
)  # fmt: skip
def test_only_declared_types_decide(
    make_commit: CommitFactory, subject: str, section: Section
) -> None:
    placed = place([make_commit(1, subject=subject, body=subject)])[sha_for(1)]
    assert placed.section is section
    assert placed.declared is (section is not Section.UNCLASSIFIED)


def test_breaking_footer_wins_and_keeps_the_reason(make_commit: CommitFactory) -> None:
    body = "fix: a\n\nWhy.\n\nBREAKING CHANGE: send a token\nwith each call\nRefs: #1\n"
    placed = place([make_commit(1, subject="fix: a", body=body)])[sha_for(1)]
    assert (placed.section, placed.breaking) == (Section.BREAKING, "send a token with each call")
    merge = make_commit(3, subject="Merge x", body="Merge x\n\nBREAKING CHANGE: y",
                        parents=(sha_for(1), sha_for(2)))  # fmt: skip
    assert place([merge])[sha_for(3)].section is Section.BREAKING


def test_hints_never_decide(make_commit: CommitFactory) -> None:
    fix, tests = make_commit(1, subject="Fix it"), make_commit(2, subject="Fix it")
    placed = sort_commits([fix, tests], {tests.sha: ["tests/test_a.py"]})
    assert [p.section for p in placed.values()] == [Section.UNCLASSIFIED] * 2
    assert [p.suggested for p in placed.values()] == [Section.FIXES, Section.INTERNAL]


def _revert(make_commit: CommitFactory, n: int, target: int, **more: object) -> Commit:
    subject = f'Revert "{target}"'
    body = f"{subject}\n\nThis reverts commit {sha_for(target)}."
    return make_commit(n, subject=subject, body=body, **more)


def test_reverts(make_commit: CommitFactory) -> None:
    one = make_commit(1, subject="feat: a", body="feat: a")
    two = _revert(make_commit, 2, 1)
    placed = place([one, two])
    assert [p.section for p in placed.values()] == [Section.REVERTED] * 2
    assert placed[one.sha].related == (two.sha,)
    assert placed[two.sha].related == (one.sha,)

    again = place([one, two, _revert(make_commit, 3, 2)])
    assert again[one.sha].section is Section.FEATURES
    assert again[two.sha].section is Section.REVERTED

    outside = place([_revert(make_commit, 5, 4)])[sha_for(5)]
    assert outside.section is Section.UNCLASSIFIED
    assert outside.note is not None
    assert sha_for(4)[:10] in outside.note


def test_reverting_a_merge_takes_back_what_it_brought(make_commit: CommitFactory) -> None:
    commits = [
        make_commit(1, subject="feat: main", body="feat: main"),
        make_commit(2, subject="feat: side", body="feat: side", parents=(sha_for(9),)),
        make_commit(3, subject="Merge side", parents=(sha_for(1), sha_for(2))),
        _revert(make_commit, 4, 3),
    ]
    placed = place(commits)
    assert placed[sha_for(1)].section is Section.FEATURES
    assert {placed[sha_for(n)].section for n in (2, 3, 4)} == {Section.REVERTED}
    assert place(commits[:3])[sha_for(3)].section is Section.MERGES


def test_co_authors(make_commit: CommitFactory) -> None:
    body = "a\n\nCo-authored-by: Ben B <b@example.invalid>\nco-authored-by: Cy <c@example.invalid>"
    assert co_authors(replace(make_commit(1), body=body)) == ("Ben B", "Cy")
