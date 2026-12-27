"""Which commits are put together, and above all which are not."""

from __future__ import annotations

import pytest

from changeplus.analysis.grouping import (
    BROAD_FILES,
    MERGED_TOGETHER,
    Facts,
    Reason,
    connect,
    group,
    label,
    words,
)


def fact(n: int, subject: str, *, body: str = "", files: dict[int, str] | None = None,
         symbols: dict[tuple[int, str], str] | None = None, merge: bool = False,
         first: bool = False, brought: tuple[int, ...] = ()) -> Facts:  # fmt: skip
    paths = {**{f: f"src/f{f}.py" for f, _ in symbols or {}}, **(files or {})}
    return Facts(sha(n), subject, body, merge, first, tuple(map(sha, brought)), paths,
                 symbols or {})  # fmt: skip


def sha(n: int) -> str:
    return f"{n:040x}"


def reasons(*commits: Facts) -> list[str]:
    return [r.code for link in connect(commits) for r in link.reasons]


def groups(*commits: Facts) -> list[tuple[int, ...]]:
    return [g.members for g in group(len(commits), connect(commits))]


def test_every_name_is_shown_with_its_own_file() -> None:
    changed = {(1, "login"): "modified", (1, "logout"): "modified", (2, "test_login"): "modified"}
    files = {1: "src/auth.py", 2: "tests/test_auth.py"}
    (link,) = connect((fact(1, "Trim names", symbols=changed, files=files),
                       fact(2, "Trim names", symbols=changed, files=files)))  # fmt: skip
    assert link.reasons[0].text == (
        "both changed login, logout in src/auth.py and test_login in tests/test_auth.py"
    )


def test_unrelated_commits_stay_alone() -> None:
    commits = (
        fact(1, "Add login form", symbols={(1, "login"): "added"}),
        fact(2, "Fix cart total", symbols={(2, "total"): "modified"}),
        fact(3, "Update readme", files={3: "README.md"}),
    )
    assert connect(commits) == ()
    assert groups(*commits) == []


@pytest.mark.parametrize("pair", [
    (fact(1, "Add login form"), fact(2, "Fix login crash")),  # one word
    (fact(1, "One", files={1: "src/a.py"}), fact(2, "Two", files={1: "src/a.py"})),  # one file
    (fact(1, "One", files={1: "src/a.py"}), fact(2, "Two", files={2: "src/b.py"})),  # one folder
    # one word and one file
    (fact(1, "Add login form", files={1: "a.py"}), fact(2, "Fix login crash", files={1: "a.py"})),
    # the same function, long after it was written
    (fact(1, "One", symbols={(1, "run"): "modified"}),
     fact(2, "Two", symbols={(1, "run"): "modified"})),
    # words that every project has
    (fact(1, "Fix failing test", symbols={(1, "run"): "modified"}),
     fact(2, "Fix test", symbols={(1, "run"): "modified"})),
    # files that every change touches
    (fact(1, "Login form", files={1: "CHANGELOG.md"}),
     fact(2, "Login form", files={1: "CHANGELOG.md"})),
    (fact(1, "Encode as UTF-8"), fact(2, "Read UTF-8")),
])  # fmt: skip
def test_one_weak_sign_is_not_enough(pair: tuple[Facts, Facts]) -> None:
    assert connect(pair) == ()


def test_two_different_signs_connect() -> None:
    one = fact(1, "Add login form", symbols={(1, "login"): "modified"})
    two = fact(2, "Fix login crash", symbols={(1, "login"): "modified"})
    (link,) = connect((one, two))
    assert [(r.code, r.strong) for r in link.reasons] == [
        ("same_symbol", False), ("shared_words", False)
    ]  # fmt: skip
    assert link.reasons[0].text == "both changed login in src/f1.py"
    assert link.reasons[0].details == {"symbols": [{"path": "src/f1.py", "name": "login"}]}
    assert link.reasons[1].details == {"words": ["login"]}


def test_what_messages_say() -> None:
    undone = fact(2, "Undo it", body=f"This reverts commit {sha(1)}.")
    assert reasons(fact(1, "One"), undone) == ["reverts"]
    assert reasons(fact(1, "One"), fact(2, "fixup! One")) == ["fixup"]
    assert reasons(fact(1, "One (#12)"), fact(2, "Two", body="See #12")) == ["same_issue"]
    assert reasons(fact(1, "PAY-7 one"), fact(2, "PAY-7 two")) == ["same_issue"]
    assert reasons(fact(1, "One #12"), fact(2, "Two #123")) == []
    release = fact(2, "Release", body="#1 #2 #3 #4")
    assert reasons(fact(1, "One #1"), release) == []
    assert reasons(*(fact(n, f"{n} #5") for n in range(11))) == [], "a tracking issue"


def test_work_on_what_another_commit_added() -> None:
    start = fact(1, "One", symbols={(1, "login"): "added"})
    assert reasons(start, fact(2, "Two", symbols={(1, "login"): "modified"})) == ["follows_up"]
    gone = connect((start, fact(2, "Two", symbols={(1, "login"): "removed"})))
    assert gone[0].reasons[0].text == "removed login in src/f1.py, which the other commit added"
    sweep = {(1, "login"): "modified", **{(1, f"other{n}"): "modified" for n in range(5)}}
    assert reasons(start, fact(2, "Two", symbols=sweep)) == []


def test_commits_that_start_many_things_connect_none() -> None:
    later = fact(2, "Two", symbols={(1, "login"): "modified"})
    many = {(n, "login"): "added" for n in range(1, 5)}
    assert reasons(fact(1, "One", symbols=many), later) == []
    first = fact(1, "One", symbols={(1, "login"): "added"}, first=True)
    assert reasons(first, later) == []


def test_moved_tests_are_not_new_work() -> None:
    files = {1: "tests/test_a.py"}
    one = fact(1, "One", files=files, symbols={(1, "test_a"): "added"})
    two = fact(2, "Two", files=files, symbols={(1, "test_a"): "modified"})
    assert connect((one, two)) == ()


def test_a_reformatting_connects_only_by_its_message() -> None:
    files = {n: f"f{n}.py" for n in range(BROAD_FILES + 1)}
    wide = fact(1, "Format login session", files=files, symbols={(1, "login"): "modified"})
    other = fact(2, "Fix login session", files={1: "f1.py"}, symbols={(1, "login"): "modified"})
    assert connect((wide, other)) == ()
    assert groups(wide, fact(2, "Undo", body=f"This reverts commit {sha(1)}")) == [(0, 1)]


def test_what_many_commits_share_connects_none() -> None:
    commits = [fact(n, f"Parser number{n}x", symbols={(1, "parse"): "modified"})
               for n in range(12)]  # fmt: skip
    assert connect(commits) == ()
    assert connect(commits[:4]) != ()


def test_commits_of_one_merge() -> None:
    def history(count: int, subject: str = "Merge pull request #1 from x/y") -> list[Facts]:
        work = [fact(n, f"number{n}x", files={1: "a.py"}) for n in range(count)]
        merge = fact(99, subject, merge=True, brought=tuple(range(count)))
        return [*work, merge]

    assert groups(*history(3)) == [(0, 1, 2)]
    assert reasons(*history(2)) == ["same_file", "same_merge"]
    assert connect(history(MERGED_TOGETHER + 1)) == ()
    for name in ("Merge branch 'main'", "Merge stable into main", "Merge branch '8.1.x' into x",
                 "Merge remote-tracking branch 'origin/develop'"):  # fmt: skip
        assert connect(history(3, name)) == (), name
    assert groups(*history(3, "Merge branch 'main-menu'")) == [(0, 1, 2)]
    apart = [fact(1, "One", files={1: "a.py"}), fact(2, "Two", files={2: "b.py"}),
             fact(99, "Merge branch 'x'", merge=True, brought=(1, 2))]  # fmt: skip
    assert connect(apart) == (), "one merge alone is one weak sign"


def test_merges_are_never_grouped() -> None:
    both = {(1, "login"): "added"}
    merge = fact(2, "Merge #12", symbols=both, merge=True)
    strong = Reason("x", "code", strong=True, text="x")
    commits = (fact(1, "Login #12", symbols=both), merge)
    assert connect(commits, [(0, 1, strong)]) == ()


def test_a_chain_does_not_swallow_everything() -> None:
    commits = [fact(n, f"{n}", body=f"#{n} #{n + 1}") for n in range(1, 9)]
    found = groups(*commits)
    assert len(found) > 1
    assert max(map(len, found)) <= 4
    assert groups(*commits) == found


def test_every_group_is_explained() -> None:
    commits = [fact(n, f"Login step{n}x", symbols={(1, "login"): "modified"}) for n in range(3)]
    (found,) = group(3, connect(commits))
    assert {i for link in found.links for i in (link.first, link.second)} == {0, 1, 2}
    assert all(r.text for link in found.links for r in link.reasons)
    assert label(commits, found) == "login"


def test_words() -> None:
    assert words("feat(auth): add Session tokens") == {"session", "token"}
    assert words("Fix entries and properties") == {"entry", "property"}
    assert words("Update the docs, fix a bug") == frozenset()
    assert words("Rename get_pager_file") == {"get_pager_file"}
